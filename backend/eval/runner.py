"""Chạy Golden Set qua hai chế độ: `retrieval` (miễn phí, mặc định) và `e2e` (live, có phí).

`retrieval`: dùng đúng mã truy hồi lai + bước cấu trúc pháp lý của production trên PostgreSQL
thật và `embedding-service` cục bộ. Rerank (Jev) và sinh câu trả lời (DeepSeek) **không** chạy:
thứ tự ứng viên là RRF, tức đúng nhánh suy giảm `rerank_khong_kha_dung` mà production dùng khi
Jev lỗi. Vì vậy chế độ này chỉ đo được nhóm độ đo truy hồi/ngữ cảnh + cổng bãi bỏ; các độ đo
cần sinh văn bản/giám khảo sẽ ở trạng thái `incomplete`.

`e2e`: gọi `POST /api/chat` qua SSE trên một stack riêng, đọc `evidence`/`answer`/`done`, rồi
đọc `traces` đã chốt sổ theo `trace_id` trong `done` để lấy chi phí và thứ hạng trước Bước cấu
trúc (`detail.eval_ranking`, chỉ có khi stack đánh giá bật `EVAL_TRACE_RANKING`). Chỉ chạy khi
người vận hành bật `--allow-paid` và đã duyệt trần chi phí.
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

from eval.results import BUDGET_REFUSAL_REASON, CaseRun, EvidenceRef, TurnRun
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
# Khoá do `pipeline/graph.py::TurnRecorder.build_detail` ghi khi `EVAL_TRACE_RANKING=true`.
RANKING_DETAIL_KEY = "eval_ranking"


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
class RankingCapture:
    """Top 10 `chunk_id` theo thứ tự Jev/RRF, chụp trước Bước cấu trúc pháp lý."""

    chunk_ids: tuple[str, ...]
    source: str

    @classmethod
    def from_detail(cls, detail: Mapping[str, object]) -> RankingCapture | None:
        """`None` = thiếu dữ liệu; `chunk_ids=()` = đã quan sát danh sách rỗng."""
        raw = detail.get(RANKING_DETAIL_KEY)
        if not isinstance(raw, dict):
            return None
        source = raw.get("source")
        chunk_ids = raw.get("chunk_ids")
        if not isinstance(source, str) or not source:
            return None
        if not isinstance(chunk_ids, list) or not all(isinstance(item, str) for item in chunk_ids):
            return None
        return cls(chunk_ids=tuple(chunk_ids), source=source)


@dataclass(frozen=True, slots=True)
class TraceSnapshot:
    """Phần `traces` mà harness cần cho một Lượt hỏi đã chốt sổ."""

    cost_usd: float | None = None
    ranking: RankingCapture | None = None


TraceSnapshotReader = Callable[[int], Awaitable[TraceSnapshot | None]]


@dataclass(frozen=True, slots=True)
class SseTurnResult:
    status: str
    answer_text: str
    evidence: tuple[EvidenceRef, ...]
    conversation_id: int | None
    trace_id: int | None
    latency_ms: int
    error_reason: str | None = None
    warnings: tuple[str, ...] = ()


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


def _warning_codes(raw: object) -> tuple[str, ...]:
    """Mã lỗi kiểm trích dẫn đã phát (frame `answer`) để chẩn đoán `answer_warning`."""
    if not isinstance(raw, list):
        return ()
    codes = [f"loi:{item['kind']}" for item in raw if isinstance(item, dict) and isinstance(item.get("kind"), str)]
    return tuple(codes)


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
        warnings: list[str] = []
        for event, payload in frames:
            if event in {"answer", "refusal"}:
                answer_text = str(payload.get("text", ""))
                status = str(payload.get("status", event))
                if event == "refusal":
                    reason = payload.get("reason")
                    error_reason = reason if isinstance(reason, str) else error_reason
                else:
                    warnings.extend(_warning_codes(payload.get("loi")))
            elif event == "evidence":
                evidence = _evidence_from_frame(payload)
                degraded_reason = payload.get("degraded_reason")
                if isinstance(degraded_reason, str) and degraded_reason:
                    warnings.append(f"degraded:{degraded_reason}")
            elif event == "error":
                status = "error"
                error_reason = str(payload.get("reason", "loi_he_thong"))
            elif event == "done":
                status = str(payload.get("status", status))
                trace_id = payload.get("trace_id") if isinstance(payload.get("trace_id"), int) else trace_id
                if isinstance(payload.get("conversation_id"), int):
                    conversation_id = payload["conversation_id"]  # type: ignore[assignment]
        return SseTurnResult(
            status=_turn_status(status, error_reason),
            answer_text=answer_text,
            evidence=evidence,
            conversation_id=conversation_id if isinstance(conversation_id, int) else None,
            trace_id=trace_id,
            latency_ms=latency_ms,
            error_reason=error_reason,
            warnings=tuple(dict.fromkeys(warnings)),
        )


def _turn_status(status: str, reason: str | None) -> str:
    # Budget Guard chặn bằng `refusal` + lý do riêng; đây là lỗi đo, không phải quan sát chất lượng.
    if status == "refusal" and reason == BUDGET_REFUSAL_REASON:
        return "budget"
    return status


class E2eConversation:
    """Chạy các Lượt hỏi của một ca trong cùng hội thoại, đọc trace đã chốt sổ từng lượt."""

    def __init__(self, client: SseChatClient, trace_reader: TraceSnapshotReader | None = None) -> None:
        self._client = client
        self._trace_reader = trace_reader
        self.history: list[tuple[str, str]] = []
        self.conversation_id: int | None = None
        self.turns: list[TurnRun] = []

    async def turn(self, question: str) -> TurnRun:
        try:
            result = await self._client.turn(
                question=question,
                history=tuple(self.history),
                conversation_id=self.conversation_id,
            )
        except httpx.HTTPError as exc:
            # 429/503 từ stack đánh giá là lỗi đo, không phải câu trả lời chất lượng.
            turn = TurnRun(status="error", error=f"{type(exc).__name__}: {exc}")
            self.turns.append(turn)
            return turn
        snapshot: TraceSnapshot | None = None
        if self._trace_reader is not None and result.trace_id is not None:
            try:
                snapshot = await self._trace_reader(result.trace_id)
            except Exception:  # thiếu trace ⇒ incomplete, không đoán chi phí/thứ hạng
                snapshot = None

        status = result.status
        error = result.error_reason if result.status == "error" else None
        if self._trace_reader is not None and snapshot is None:
            status = "error"
            error = "thieu_trace"
        turn = TurnRun(
            status=status,
            evidence=result.evidence,
            cited_chunk_ids=cited_chunk_ids(result.answer_text, result.evidence),
            answer_text=result.answer_text,
            latency_ms=result.latency_ms,
            cost_usd=snapshot.cost_usd if snapshot is not None else None,
            trace_id=result.trace_id,
            refusal_reason=result.error_reason,
            warnings=result.warnings,
            ranked_candidates=snapshot.ranking.chunk_ids if snapshot and snapshot.ranking else None,
            ranking_source=snapshot.ranking.source if snapshot and snapshot.ranking else None,
            error=error,
        )
        self.turns.append(turn)
        if turn.failed:
            return turn
        self.conversation_id = result.conversation_id or self.conversation_id
        self.history.append((question, result.answer_text))
        return turn


def _sum_or_none(values: Sequence[float | None]) -> float | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def build_case_run(
    case: GoldenCase,
    turns: Sequence[TurnRun],
    *,
    status: str | None = None,
    error: str | None = None,
) -> CaseRun:
    """Gộp các Lượt hỏi đã phát thành `CaseRun`; trường cấp ca lấy từ lượt cuối.

    `status`/`error` cho phép CLI đánh dấu ca bị dừng vì ngân sách hoặc chi phí không xác định.
    """
    final = turns[-1] if turns else None
    resolved_status = status or (final.status if final is not None else "error")
    resolved_error = error if error is not None else (final.error if final is not None else None)
    return CaseRun(
        case_id=case.id,
        mode="e2e",
        status=resolved_status,
        ranked_candidates=final.ranked_candidates if final is not None else None,
        evidence=final.evidence if final is not None else (),
        cited_chunk_ids=final.cited_chunk_ids if final is not None else (),
        answer_text=final.answer_text if final is not None else "",
        latency_ms=final.latency_ms if final is not None else None,
        cost_usd=_sum_or_none([turn.cost_usd for turn in turns]),
        refusal_reason=final.refusal_reason if final is not None else None,
        warnings=tuple(dict.fromkeys(code for turn in turns for code in turn.warnings)),
        ranking_source=final.ranking_source if final is not None else None,
        error=resolved_error,
        turns=tuple(turns),
    )


def build_embedding_client(settings: Settings, http_client: httpx.AsyncClient) -> HttpEmbeddingClient:
    return HttpEmbeddingClient(http_client, settings, timeout_seconds=30.0)


def corpus_dir_for(settings: Settings) -> Path:
    return settings.resolved_corpus_dir()
