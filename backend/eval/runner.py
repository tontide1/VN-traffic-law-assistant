"""Chạy Golden Set qua hai chế độ: `retrieval` (miễn phí, mặc định) và `e2e` (live, có phí).

`retrieval`: dùng đúng mã truy hồi lai + bước cấu trúc pháp lý của production trên PostgreSQL
thật và `embedding-service` cục bộ. Rerank (Jev) và sinh câu trả lời (DeepSeek) **không** chạy:
thứ tự ứng viên là RRF, tức đúng nhánh suy giảm `rerank_khong_kha_dung` mà production dùng khi
Jev lỗi. Vì vậy chế độ này chỉ đo được nhóm độ đo truy hồi/ngữ cảnh + cổng bãi bỏ; các độ đo
cần sinh văn bản/giám khảo sẽ ở trạng thái `incomplete`.

`e2e`: gọi `POST /api/chat` qua SSE trên một stack riêng, đọc `evidence`/`answer`/`done`, lấy
chi phí thật từ `traces` bằng `trace_cost`. Chỉ chạy khi người vận hành bật `--allow-paid`.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
from psycopg_pool import AsyncConnectionPool

from eval.results import CaseRun, EvidenceRef
from eval.schema import GoldenCase
from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.db.vector import VectorStore
from traffic_law_chatbot.pipeline.legal_address import AliasMap, extract_legal_addresses
from traffic_law_chatbot.providers.embedding import HttpEmbeddingClient
from traffic_law_chatbot.providers.ports import EmbeddingClient
from traffic_law_chatbot.retrieval.hybrid import hybrid_retrieve
from traffic_law_chatbot.retrieval.ports import DocumentSearch
from traffic_law_chatbot.retrieval.structure import LegalStructureStep

CITE = re.compile(r"\[(\d+)\]")


@dataclass(frozen=True, slots=True)
class TurnDependencies:
    settings: Settings
    pipeline: PipelineConfig
    pool: AsyncConnectionPool
    document_search: DocumentSearch
    vector_store: VectorStore
    embedding_client: EmbeddingClient
    alias_map: AliasMap


async def run_retrieval_case(case: GoldenCase, deps: TurnDependencies) -> CaseRun:
    """Đo truy hồi + bằng chứng cuối của một ca mà không gọi model trả phí."""
    try:
        addresses = extract_legal_addresses(case.question, deps.alias_map)
        retrieved = await hybrid_retrieve(
            case.queries,
            embedding_client=deps.embedding_client,
            document_search=deps.document_search,
            vector_store=deps.vector_store,
            rrf_k=deps.pipeline.retrieval.rrf_k,
            candidates=deps.pipeline.retrieval.candidates,
        )
        ordered = retrieved.candidates[: deps.pipeline.retrieval.evidence_count]
        outcome = await LegalStructureStep(deps.pool).run(ordered, addresses)
    except Exception as exc:  # lỗi phải thành ca lỗi, không được im lặng
        return CaseRun(case_id=case.id, mode="retrieval", status="error", error=f"{type(exc).__name__}: {exc}")

    evidence = tuple(
        EvidenceRef(chunk_id=chunk.chunk_id, n=chunk.n, hieu_luc=chunk.hieu_luc, text=chunk.noi_dung)
        for chunk in outcome.chunks
    )
    answered = outcome.metadata_only or bool(evidence)
    return CaseRun(
        case_id=case.id,
        mode="retrieval",
        status="answer" if answered else "refusal",
        ranked_candidates=tuple(retrieved.candidates),
        evidence=evidence,
    )


async def run_retrieval_suite(
    cases: Sequence[GoldenCase],
    deps: TurnDependencies,
    *,
    limit: int | None = None,
) -> dict[str, CaseRun]:
    selected = cases if limit is None else cases[:limit]
    runs: dict[str, CaseRun] = {}
    for case in selected:
        runs[case.id] = await run_retrieval_case(case, deps)
    return runs


# --- e2e qua SSE ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SseTurnResult:
    status: str
    answer_text: str
    evidence: tuple[EvidenceRef, ...]
    conversation_id: int | None
    trace_id: int | None
    latency_ms: int
    error_reason: str | None = None


def cited_chunk_ids(answer_text: str, evidence: Sequence[EvidenceRef]) -> tuple[str, ...]:
    """`[n]` → `chunk_id` của bằng chứng tương ứng; bỏ chỉ số ngoài phạm vi."""
    by_n = {item.n: item.chunk_id for item in evidence}
    cited: list[str] = []
    for match in CITE.finditer(answer_text):
        chunk_id = by_n.get(int(match.group(1)))
        if chunk_id is not None and chunk_id not in cited:
            cited.append(chunk_id)
    return tuple(cited)


def parse_sse_frames(lines: Sequence[str]) -> list[tuple[str, dict[str, object]]]:
    """Ghép cặp `event:`/`data:` của SSE; bỏ qua frame không đúng lược đồ."""
    frames: list[tuple[str, dict[str, object]]] = []
    event: str | None = None
    for line in lines:
        if line.startswith("event:"):
            event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            raw = line[len("data:") :].strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except ValueError:
                continue
            if event and isinstance(payload, dict):
                frames.append((event, payload))
            event = None
        elif not line.strip():
            event = None
    return frames


def _evidence_from_frame(payload: Mapping[str, object]) -> tuple[EvidenceRef, ...]:
    raw = payload.get("chunks")
    if not isinstance(raw, list):
        return ()
    evidence: list[EvidenceRef] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        chunk_id = item.get("chunk_id")
        n = item.get("n")
        if not isinstance(chunk_id, str) or not isinstance(n, int):
            continue
        hieu_luc = item.get("hieu_luc")
        evidence.append(
            EvidenceRef(
                chunk_id=chunk_id,
                n=n,
                hieu_luc=hieu_luc if hieu_luc in {"con_hieu_luc", "bi_sua_doi", "bi_bai_bo"} else "con_hieu_luc",  # type: ignore[arg-type]
                text=str(item.get("noi_dung", "")),
            )
        )
    return tuple(evidence)


class SseChatClient:
    """Gửi lượt hỏi tới `POST {base}/api/chat` và đọc các frame SSE cần cho đánh giá."""

    def __init__(self, client: httpx.AsyncClient, base_url: str, *, cookies: Mapping[str, str] | None = None) -> None:
        self._client = client
        self._base = base_url.rstrip("/")
        self._cookies = dict(cookies or {})

    async def turn(
        self, *, question: str, history: Sequence[tuple[str, str]], conversation_id: int | None
    ) -> SseTurnResult:
        body = {
            "question": question,
            "history": [{"question": q, "answer": a} for q, a in history],
            "conversation_id": conversation_id,
        }
        started = time.perf_counter()
        lines: list[str] = []
        async with self._client.stream(
            "POST",
            f"{self._base}/api/chat",
            json=body,
            cookies=self._cookies,
            timeout=120.0,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                lines.append(line)

        latency_ms = int((time.perf_counter() - started) * 1000)
        frames = parse_sse_frames(lines)
        status = "error"
        answer_text = ""
        evidence: tuple[EvidenceRef, ...] = ()
        conversation_id = body["conversation_id"]
        trace_id: int | None = None
        error_reason: str | None = None
        for event, payload in frames:
            if event in {"answer", "refusal"}:
                answer_text = str(payload.get("text", ""))
                status = str(payload.get("status", event))
                error_reason = payload.get("reason") if event == "refusal" else error_reason  # type: ignore[assignment]
            elif event == "evidence":
                evidence = _evidence_from_frame(payload)
            elif event == "error":
                status = "error"
                error_reason = str(payload.get("reason", "loi_he_thong"))
            elif event == "done":
                status = str(payload.get("status", status))
                trace_id = payload.get("trace_id") if isinstance(payload.get("trace_id"), int) else trace_id
                if isinstance(payload.get("conversation_id"), int):
                    conversation_id = payload["conversation_id"]  # type: ignore[assignment]
        return SseTurnResult(
            status=status,
            answer_text=answer_text,
            evidence=evidence,
            conversation_id=conversation_id if isinstance(conversation_id, int) else None,
            trace_id=trace_id,
            latency_ms=latency_ms,
            error_reason=error_reason,
        )


TraceCostReader = Callable[[int], Awaitable[float | None]]


async def run_e2e_case(
    case: GoldenCase,
    client: SseChatClient,
    *,
    trace_cost: TraceCostReader | None = None,
) -> CaseRun:
    """Chạy các lượt của một ca trong cùng hội thoại; chỉ chấm lượt cuối."""
    history: list[tuple[str, str]] = []
    conversation_id: int | None = None
    last: SseTurnResult | None = None
    try:
        for question in case.turns:
            last = await client.turn(question=question, history=history, conversation_id=conversation_id)
            if last.status == "error":
                break
            conversation_id = last.conversation_id or conversation_id
            history.append((question, last.answer_text))
    except Exception as exc:  # ca lỗi không được tính là đạt
        return CaseRun(case_id=case.id, mode="e2e", status="error", error=f"{type(exc).__name__}: {exc}")
    if last is None:
        return CaseRun(case_id=case.id, mode="e2e", status="error", error="không chạy được lượt nào")

    cost: float | None = None
    if trace_cost is not None and last.trace_id is not None:
        try:
            cost = await trace_cost(last.trace_id)
        except Exception:  # thiếu chi phí ⇒ metric incomplete, không phải 0
            cost = None
    return CaseRun(
        case_id=case.id,
        mode="e2e",
        status=last.status,
        evidence=last.evidence,
        cited_chunk_ids=cited_chunk_ids(last.answer_text, last.evidence),
        answer_text=last.answer_text,
        latency_ms=last.latency_ms,
        cost_usd=cost,
        error=last.error_reason if last.status == "error" else None,
    )


async def run_e2e_suite(
    cases: Sequence[GoldenCase],
    client: SseChatClient,
    *,
    trace_cost: TraceCostReader | None = None,
) -> dict[str, CaseRun]:
    return {case.id: await run_e2e_case(case, client, trace_cost=trace_cost) for case in cases}


def build_embedding_client(settings: Settings, http_client: httpx.AsyncClient) -> HttpEmbeddingClient:
    return HttpEmbeddingClient(http_client, settings, timeout_seconds=30.0)


def corpus_dir_for(settings: Settings) -> Path:
    return settings.resolved_corpus_dir()
