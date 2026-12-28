"""Đồ thị LangGraph, phát SSE ngay khi chạy và bàn giao số liệu lượt (P3-01, P3-08).

Mỗi lượt dựng một `StateGraph` ngắn (`analyze -> retrieve_and_rerank -> legal_structure ->
generate -> citation_check`) với closure mang theo provider, ngân sách thời gian và hàng đợi
SSE. Node đẩy `SseFrame` vào queue ngay tại thời điểm phát; `stream_turn` chuyển queue thành
async iterator để `StreamingResponse` không phải chờ cả đồ thị.

P4 tách hẳn tầng lưu trữ: module này **không** mở DB để ghi `traces`/`turns` mà bàn giao
`TurnRecorder` (kèm `events` đã phát) qua `on_finished` trong task nền shielded, để
`api/chat.py` quyết toán ngân sách và lưu lượt.

Quy ước quan trọng:

* Câu hỏi > 500 ký tự trả `refusal(vuot_tran_do_dai)` trước khi vào đồ thị (không phát
  `analyzing`).
* Quyết định sinh lại dựa trên `attempt` + lỗi kiểm trích dẫn (nặng **hoặc** mềm), **không**
  dựa trên `CitationCheckOutcome.status` (status `answer_warning` xuất hiện cả khi lần 1 còn
  lỗi nặng).
* `detail.metadata_only` lấy từ `StructureOutcome.metadata_branch`; nhánh metadata không có
  nguồn cấp điều (`82/2024`) trả câu tất định với `chunks=()` và không phát `retrieving`.
* `detail.eval_ranking` chỉ xuất hiện khi `EVAL_TRACE_RANKING=true` (stack đánh giá, ADR-0010):
  top 10 `chunk_id` theo thứ tự Jev/RRF fallback, chụp **trước** Bước cấu trúc pháp lý.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any

from langgraph.graph import END, StateGraph
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import MAX_EVIDENCE_COUNT, MAX_QUESTION_CHARS, PipelineConfig, Settings
from traffic_law_chatbot.db.vector import VectorStore
from traffic_law_chatbot.pipeline.analyzer import QuestionTooLongError, analyze_question
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.generator import (
    GENERATOR_MAX_TOKENS,
    DocumentGuard,
    build_metadata_only_answer,
    build_retry_messages,
    generate_answer,
)
from traffic_law_chatbot.pipeline.legal_address import AliasMap, build_alias_map
from traffic_law_chatbot.pipeline.types import (
    AnalyzerOutput,
    ChatContext,
    CheckErrorData,
    EvidenceChunk,
    GraphState,
    LegalAddress,
    RerankOutcome,
    RetrievalOutcome,
    SseEventName,
    SseFrame,
)
from traffic_law_chatbot.providers.openrouter import ProviderError
from traffic_law_chatbot.providers.ports import (
    DecisionClient,
    EmbeddingClient,
    GateResult,
    LLMClient,
    LLMResult,
    RerankCandidate,
    Usage,
)
from traffic_law_chatbot.retrieval.hybrid import hybrid_retrieve
from traffic_law_chatbot.retrieval.ports import DocumentSearch
from traffic_law_chatbot.retrieval.structure import LegalStructureStep, StructureOutcome

LOGGER = logging.getLogger(__name__)

# Trần thời gian tĩnh của spec §4.4 (Generator/Retry nới theo ADR-0016); giá trị chạy thực
# luôn là min(cấu hình, remaining - reserve).
ANALYZER_CAP_SECONDS = 3.5
EMBEDDING_CAP_SECONDS = 2.3
RERANK_CAP_SECONDS = 2.0
GENERATOR_CAP_SECONDS = 20.0
RETRY_CAP_SECONDS = 19.6
GENERAL_RESERVE_SECONDS = 20.8
GENERATOR_RESERVE_SECONDS = 20.4
RETRY_RESERVE_SECONDS = 0.8
MIN_RETRY_BUDGET_SECONDS = 2.0

RERANK_DEGRADED_REASON = "rerank_khong_kha_dung"
CLIENT_CANCELLED_REASON = "client_cancelled"

MESSAGE_TIMEOUT = "Mình chưa trả lời được câu này do quá thời gian. Bạn thử lại sau nhé."
MESSAGE_ERROR = "Mình chưa trả lời được câu này do lỗi hệ thống. Bạn thử lại sau nhé."

TERMINAL_STATUSES = {"answer", "answer_warning", "refusal", "xa_giao", "error"}

_END = object()
_BACKGROUND_TASKS: set[asyncio.Task[None]] = set()

_DOCUMENTS_SQL = """
SELECT doc_id, label, status, status_note, loaded
FROM documents
WHERE doc_id = ANY(%s)
"""

_CANDIDATE_TEXTS_SQL = """
SELECT chunk_id, header, body
FROM chunks
WHERE chunk_id = ANY(%s)
"""


class TurnError(RuntimeError):
    """Lỗi có `reason` ổn định của một lượt; tầng SSE đổi thành event `error` + `done`."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class _UnavailableEmbedding:
    """Nhúng luôn lỗi: dùng khi bước embedding vượt ngân sách để giữ nhánh BM25."""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise ProviderError("embedding_khong_kha_dung")


@dataclass(frozen=True, slots=True)
class TurnDependencies:
    """Provider, kho dữ liệu và cấu hình cần cho một lượt chat."""

    settings: Settings
    pipeline: PipelineConfig
    pool: AsyncConnectionPool
    document_search: DocumentSearch
    vector_store: VectorStore
    decision_client: DecisionClient
    llm_client: LLMClient
    embedding_client: EmbeddingClient
    alias_map: AliasMap


@dataclass(frozen=True, slots=True)
class _MetadataDocument:
    doc_id: str
    label: str
    status: str
    status_note: str
    loaded: bool


@dataclass(frozen=True, slots=True)
class _MetadataProbe:
    """Văn bản `loaded=false` trong câu hỏi và việc câu hỏi có kèm văn bản đã nạp hay không."""

    documents: tuple[_MetadataDocument, ...]
    has_loaded: bool


def _usage_dict(usage: Usage, cost: float) -> dict[str, object]:
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cost": round(float(cost), 6),
        "prompt_tokens_details": {"cached_tokens": usage.cached_tokens},
        "completion_tokens_details": {"reasoning_tokens": usage.reasoning_tokens},
    }


def _merge_structure_outcomes(
    evidence_outcome: StructureOutcome,
    metadata_outcome: StructureOutcome,
) -> StructureOutcome:
    """Ghép bằng chứng truy hồi với chunk nguồn metadata; metadata không làm mất truy hồi.

    Truy hồi thật thường trả đủ `MAX_EVIDENCE_COUNT`, nên phải **giữ chỗ trước** cho chunk
    nguồn metadata (Điều 52, 94/2026:Điều41, ...) rồi mới cắt phần đuôi truy hồi; nếu nối
    tuần tự, metadata bị đánh rơi 100% khi bằng chứng đã đầy 10 ô.

    Một chunk metadata có thể trùng chunk nằm trong phần đuôi truy hồi bị cắt. Khử trùng lặp
    theo **prefix thực sự được chọn** (không phải toàn bộ evidence) để chunk đó vẫn vào bằng
    chứng qua nhánh metadata thay vì bị bỏ cả hai phía.
    """
    evidence_chunks: list[EvidenceChunk] = []
    evidence_ids: set[str] = set()
    for chunk in evidence_outcome.chunks:
        if chunk.chunk_id in evidence_ids:
            continue
        evidence_ids.add(chunk.chunk_id)
        evidence_chunks.append(chunk)

    metadata_chunks: list[EvidenceChunk] = []
    metadata_ids: set[str] = set()
    for chunk in metadata_outcome.chunks:
        if chunk.chunk_id in metadata_ids:
            continue
        metadata_ids.add(chunk.chunk_id)
        metadata_chunks.append(chunk)
    metadata_chunks = metadata_chunks[:MAX_EVIDENCE_COUNT]

    evidence_slots = MAX_EVIDENCE_COUNT - len(metadata_chunks)
    selected_evidence = evidence_chunks[: max(0, evidence_slots)]
    selected_ids = {chunk.chunk_id for chunk in selected_evidence}
    metadata_chunks = [chunk for chunk in metadata_chunks if chunk.chunk_id not in selected_ids]

    # Chunk metadata trùng chunk đã chọn khỏi evidence giải phóng ô: lấp bằng evidence kế tiếp.
    free_slots = MAX_EVIDENCE_COUNT - len(selected_evidence) - len(metadata_chunks)
    if free_slots > 0:
        taken = selected_ids | {chunk.chunk_id for chunk in metadata_chunks}
        for chunk in evidence_chunks:
            if len(selected_evidence) >= evidence_slots + free_slots:
                break
            if chunk.chunk_id in taken:
                continue
            taken.add(chunk.chunk_id)
            selected_evidence.append(chunk)

    merged = [*selected_evidence, *metadata_chunks]
    chunks = [replace(chunk, n=index) for index, chunk in enumerate(merged, start=1)]
    return StructureOutcome(
        chunks=tuple(chunks),
        allowed_repealed_chunk_ids=tuple(
            dict.fromkeys((*evidence_outcome.allowed_repealed_chunk_ids, *metadata_outcome.allowed_repealed_chunk_ids))
        ),
        metadata_only=False,
        metadata_branch=evidence_outcome.metadata_branch or metadata_outcome.metadata_branch,
    )


def _error_wire(errors: Sequence[CheckErrorData]) -> list[dict[str, object]]:
    return [error.to_wire_dict() for error in errors]


def _unique_notes(chunks: Sequence[EvidenceChunk]) -> list[str]:
    notes: list[str] = []
    for chunk in chunks:
        for note in chunk.ghi_chu:
            if note and note not in notes:
                notes.append(note)
    return notes


@dataclass
class TurnRecorder:
    """Tích luỹ số liệu của một lượt để dựng `detail` và chi phí trace."""

    started: float
    deadline_seconds: float
    clock: Callable[[], float] = time.monotonic
    ms: dict[str, int] = field(default_factory=dict)
    analyzer_usage: Usage = field(default_factory=Usage)
    analyzer_cost: float = 0.0
    analyzer_fallback: bool = False
    analyzer_called: bool = False
    jev_cost: float = 0.0
    rerank_called: bool = False
    generations: list[dict[str, object]] = field(default_factory=list)
    degraded_reasons: list[str] = field(default_factory=list)
    metadata_only: bool = False
    status: str = "error"
    intent: str | None = None
    cost_unknown: bool = False
    total_ms: int | None = None
    # Cờ stack đánh giá: chỉ khi bật mới ghi thứ hạng trước Bước cấu trúc vào `detail`.
    capture_ranking: bool = False
    ranking: tuple[str, ...] | None = None
    ranking_source: str | None = None
    # Frame **đã phát** (append ngay trước `yield`), dùng lại làm replay của `turns.payload`.
    events: list[tuple[SseEventName, dict[str, object]]] = field(default_factory=list)

    def remaining(self) -> float:
        return self.deadline_seconds - (self.clock() - self.started)

    def elapsed_ms(self) -> int:
        return max(0, int((self.clock() - self.started) * 1000))

    def mark(self, step: str, since: float) -> None:
        self.ms[step] = max(0, int((self.clock() - since) * 1000))

    def add_degraded(self, reason: str) -> None:
        if reason not in self.degraded_reasons:
            self.degraded_reasons.append(reason)

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons)

    def add_gate(self, gate: GateResult) -> None:
        """Chốt chi phí Gate ngay khi xong để huỷ giữa Rewriter không làm hụt trace."""
        self.analyzer_called = True
        self.analyzer_usage = gate.usage
        self.analyzer_cost = gate.cost_usd
        self.cost_unknown = self.cost_unknown or gate.cost_unknown

    def add_analyzer(self, output: AnalyzerOutput) -> None:
        self.analyzer_called = True
        self.analyzer_usage = output.usage
        self.analyzer_cost = output.cost_usd
        self.analyzer_fallback = output.fallback_used
        self.intent = output.intent
        self.cost_unknown = self.cost_unknown or output.cost_unknown

    def add_generation(self, result: LLMResult, attempt: int) -> None:
        self.generations.append(
            {
                "attempt": attempt,
                "usage": _usage_dict(result.usage, result.cost_usd),
                "latency_ms": result.latency_ms,
                "finish_reason": result.finish_reason,
            }
        )
        self.cost_unknown = self.cost_unknown or result.cost_unknown

    def total_cost(self) -> float:
        generation_cost = sum(float(item["usage"]["cost"]) for item in self.generations)  # type: ignore[index]
        return self.analyzer_cost + self.jev_cost + generation_cost

    def build_detail(self) -> dict[str, Any]:
        total_ms = self.total_ms if self.total_ms is not None else self.elapsed_ms()
        detail: dict[str, Any] = {
            "ms": {**self.ms, "total": total_ms},
            "generations": list(self.generations),
            "chi_phi": {
                "total_usd": round(self.total_cost(), 6),
                "cost_unknown": self.cost_unknown,
            },
            "degraded_reasons": list(self.degraded_reasons),
            "metadata_only": self.metadata_only,
        }
        # Admin SPA đếm lần gọi model theo sự hiện diện của hai khoá này.
        if self.analyzer_called:
            detail["analyzer"] = {
                "usage": _usage_dict(self.analyzer_usage, self.analyzer_cost),
                "fallback_used": self.analyzer_fallback,
                "intent": self.intent,
            }
        if self.rerank_called:
            detail["jev"] = {"cost_usd": round(self.jev_cost, 6)}
        if self.capture_ranking and self.ranking is not None:
            # `ranking=None` (thiếu dữ liệu) khác danh sách rỗng đã quan sát; ADR-0010 yêu cầu
            # phân biệt hai trường hợp này khi so ablation và đọc trace đã chốt sổ. Khoá này do
            # `eval/runner.py::RankingCapture` đọc lại theo `trace_id`.
            detail["eval_ranking"] = {
                "source": self.ranking_source or "rrf",
                "chunk_ids": list(self.ranking),
            }
        return detail


FinishedCallback = Callable[[TurnRecorder, str, str | None], Awaitable[None]]
"""Bàn giao lượt cho tầng API: `callback(recorder, status, reason)`, gọi đúng một lần."""


class _Finalizer:
    """Gọi callback bàn giao lượt đúng một lần trong task nền shielded."""

    def __init__(self, on_finished: FinishedCallback | None, recorder: TurnRecorder) -> None:
        self._on_finished = on_finished
        self._recorder = recorder
        self._scheduled = False
        self._task: asyncio.Task[None] | None = None

    def schedule(self, *, status: str, reason: str | None = None) -> None:
        if self._scheduled or self._on_finished is None:
            return
        self._scheduled = True
        on_finished = self._on_finished
        recorder = self._recorder

        async def run() -> None:
            await asyncio.shield(on_finished(recorder, status, reason))

        task = asyncio.create_task(run())
        self._task = task
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_finish_background_task)

    async def wait(self) -> None:
        """Chờ lần bàn giao hoàn tất khi stream kết thúc bình thường.

        Lỗi ở bước này không được phá hợp đồng SSE đã hoàn tất (`done` đã phát) nên chỉ nuốt;
        lỗi đã được log ở `_finish_background_task`.
        """
        if self._task is not None:
            try:
                await asyncio.shield(self._task)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass


def _finish_background_task(task: asyncio.Task[None]) -> None:
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    # Lấy exception để asyncio không báo "Task exception was never retrieved", đồng thời log
    # để lỗi bàn giao lượt không biến mất khỏi log vận hành.
    error = task.exception()
    if error is not None:
        LOGGER.error("bàn giao lượt trong task nền thất bại", exc_info=error)


class _TurnRunner:
    """Closure của một lượt: node đọc state, phát frame và cập nhật recorder."""

    def __init__(
        self,
        *,
        question: str,
        context: ChatContext,
        dependencies: TurnDependencies,
        recorder: TurnRecorder,
        emit: Callable[[SseFrame], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.question = question
        self.context = context
        self.deps = dependencies
        self.recorder = recorder
        self.clock = clock
        self._emit_frame = emit
        self._structure = LegalStructureStep(dependencies.pool)
        self._metadata_outcome: StructureOutcome | None = None
        self._metadata_documents: tuple[_MetadataDocument, ...] = ()
        self._ordered_candidates: tuple[str, ...] = ()

    def emit(self, event: SseEventName, data: dict[str, object]) -> None:
        self._emit_frame(SseFrame(event=event, data=data))

    async def _billable[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Gọi model có thể tính phí: huỷ/timeout/lỗi provider khi chưa nhận cost ⇒ unknown.

        `total_cost()` vì thế là cận dưới; caller quyết toán `max(recorded, reserved)` thay vì
        tin một con số 0 chưa chắc đúng. Việc không gọi model (truy hồi DB, citation check)
        không đụng tới cờ này.
        """
        try:
            return await call()
        except (asyncio.CancelledError, TimeoutError, ProviderError):
            self.recorder.cost_unknown = True
            raise

    def _guards(self) -> tuple[DocumentGuard, ...]:
        return tuple(
            DocumentGuard(label=document.label, status=document.status, status_note=document.status_note)
            for document in self._metadata_documents
        )

    # -- ngân sách động --------------------------------------------------------

    def _step_timeout(self, cap: float, *, config_cap: float | None = None) -> float:
        limit = cap if config_cap is None else min(cap, config_cap)
        return max(0.05, min(limit, self.recorder.remaining() - GENERAL_RESERVE_SECONDS))

    def _generator_timeout(self, attempt: int) -> float:
        config_cap = self.deps.pipeline.generator.timeout_seconds
        remaining = self.recorder.remaining()
        if attempt <= 1:
            # Chỉ giữ chỗ cho Retry khi phần còn lại thật sự đủ để chạy nó; nếu không,
            # trả thời gian cho Generator #1 thay vì bóp xuống 50ms.
            reserve = GENERATOR_RESERVE_SECONDS
            if remaining - reserve < MIN_RETRY_BUDGET_SECONDS:
                reserve = RETRY_RESERVE_SECONDS
            return max(0.05, min(GENERATOR_CAP_SECONDS, config_cap, remaining - reserve))
        return max(0.05, min(RETRY_CAP_SECONDS, config_cap, remaining - RETRY_RESERVE_SECONDS))

    # -- dữ liệu phụ -----------------------------------------------------------

    async def _probe_metadata(self, addresses: Sequence[LegalAddress]) -> _MetadataProbe | None:
        doc_ids = tuple(dict.fromkeys(doc_id for address in addresses for doc_id in address.resolved_doc_ids))
        if not doc_ids:
            return None
        async with self.deps.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_DOCUMENTS_SQL, (list(doc_ids),))
            rows = await cur.fetchall()
        documents = tuple(_MetadataDocument(**row) for row in rows)
        metadata_documents = tuple(document for document in documents if not document.loaded)
        if not metadata_documents:
            return None
        return _MetadataProbe(
            documents=metadata_documents,
            has_loaded=any(document.loaded for document in documents),
        )

    async def _candidate_texts(self, chunk_ids: Sequence[str]) -> dict[str, str]:
        async with self.deps.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_CANDIDATE_TEXTS_SQL, (list(chunk_ids),))
            rows = await cur.fetchall()
        return {str(row["chunk_id"]): f"{row['header']}\n{row['body']}" for row in rows}

    # -- node -----------------------------------------------------------------

    async def analyze(self, state: GraphState) -> dict[str, object]:
        self.emit("analyzing", {})
        started = self.clock()
        try:
            output = await self._billable(
                lambda: analyze_question(
                    self.question,
                    history=self.context.history,
                    alias_map=self.deps.alias_map,
                    decision_client=self.deps.decision_client,
                    llm_client=self.deps.llm_client,
                    pipeline=self.deps.pipeline,
                    settings=self.deps.settings,
                    clock=self.clock,
                    timeout_seconds=self._step_timeout(
                        ANALYZER_CAP_SECONDS,
                        config_cap=self.deps.pipeline.analyzer.timeout_seconds,
                    ),
                    on_gate=self.recorder.add_gate,
                )
            )
        except QuestionTooLongError:
            self.recorder.mark("analyzer", started)
            return self._refusal("vuot_tran_do_dai")
        except ProviderError as exc:
            self.recorder.mark("analyzer", started)
            raise TurnError(exc.reason, MESSAGE_ERROR) from exc

        self.recorder.mark("analyzer", started)
        self.recorder.add_analyzer(output)

        if output.intent == "xa_giao":
            self.recorder.status = "xa_giao"
            self.emit("answer", {"text": "", "status": "xa_giao", "degraded": False, "loi": []})
            return {"analyzer": output, "status": "xa_giao"}
        if output.intent != "phap_luat":
            reason = "injection" if output.intent == "injection" else "ngoai_pham_vi"
            return {**self._refusal(reason), "analyzer": output}

        probe = await self._probe_metadata(output.addresses)
        if probe is None:
            return {"analyzer": output}

        self._metadata_documents = probe.documents
        if probe.has_loaded:
            # Câu hỏi trộn văn bản đã nạp: vẫn truy hồi bình thường, chỉ giữ cảnh báo kho
            # cho văn bản `loaded=false` để ghép vào bằng chứng cuối.
            return {"analyzer": output}

        try:
            async with asyncio.timeout(self._step_timeout(ANALYZER_CAP_SECONDS)):
                outcome = await self._structure.run((), output.addresses)
        except TimeoutError as exc:
            raise TurnError("timeout", MESSAGE_TIMEOUT) from exc

        if outcome.metadata_only:
            document = probe.documents[0]
            answer = build_metadata_only_answer(document.status_note, label=document.label)
            self.recorder.metadata_only = True
            self.recorder.status = "answer"
            self.emit(
                "answer",
                {"text": answer.normalized_text, "status": "answer", "degraded": self.recorder.degraded, "loi": []},
            )
            return {
                "analyzer": output,
                "status": "answer",
                "chunks": (),
                "metadata_only": True,
                "citation": answer,
            }

        # Nhánh metadata còn nguồn: giữ outcome để bước cấu trúc dùng lại, khỏi truy hồi lần nữa.
        self._metadata_outcome = outcome
        return {"analyzer": output}

    async def retrieve_and_rerank(self, state: GraphState) -> dict[str, object]:
        self.emit("retrieving", {})
        analysis = state.get("analyzer")
        if analysis is None:
            return {}

        if self._metadata_outcome is not None:
            # Văn bản chỉ có metadata: nguồn đã chọn qua `relations`, không có gì để xếp hạng.
            return {"retrieval": RetrievalOutcome(), "rerank": RerankOutcome()}

        started = self.clock()

        async def retrieve(embedding: EmbeddingClient) -> RetrievalOutcome:
            return await hybrid_retrieve(
                analysis.queries,
                embedding_client=embedding,
                document_search=self.deps.document_search,
                vector_store=self.deps.vector_store,
                rrf_k=self.deps.pipeline.retrieval.rrf_k,
                candidates=self.deps.pipeline.retrieval.candidates,
            )

        try:
            async with asyncio.timeout(
                self._step_timeout(
                    EMBEDDING_CAP_SECONDS,
                    config_cap=self.deps.pipeline.embedding.timeout_seconds,
                )
            ):
                retrieval = await retrieve(self.deps.embedding_client)
        except TimeoutError:
            # Dense quá hạn bị cắt theo thứ tự ưu tiên của spec; BM25 trong RAM vẫn chạy và
            # `hybrid_retrieve` tự thêm `dense_khong_kha_dung` như một lần suy giảm.
            retrieval = await retrieve(_UnavailableEmbedding())
        self.recorder.mark("retrieval", started)

        reasons = list(retrieval.degraded_reasons)
        candidates = tuple(retrieval.candidates)
        ordered = candidates
        ranking_source = "rrf"
        if candidates:
            texts = await self._candidate_texts(candidates)
            rerank_candidates = [
                RerankCandidate(chunk_id=chunk_id, text=texts.get(chunk_id, "")) for chunk_id in candidates
            ]
            jev_started = self.clock()
            rerank_timeout = self._step_timeout(
                RERANK_CAP_SECONDS,
                config_cap=self.deps.pipeline.rerank.timeout_seconds,
            )
            try:
                # Provider tự áp `timeout` để `httpx` kịp ném lỗi và mở circuit breaker; trần
                # ngoài chỉ là lưới an toàn cho Fake/implementation không tôn trọng tham số.
                async with asyncio.timeout(rerank_timeout + 0.1):
                    result = await self._billable(
                        lambda: self.deps.decision_client.rerank(
                            self.question,
                            rerank_candidates,
                            timeout_seconds=rerank_timeout,
                        )
                    )
            except Exception:
                reasons.append(RERANK_DEGRADED_REASON)
            else:
                self.recorder.rerank_called = True
                self.recorder.jev_cost += result.cost_usd
                self.recorder.cost_unknown = self.recorder.cost_unknown or result.cost_unknown
                if len(result.scores) != len(candidates):
                    reasons.append(RERANK_DEGRADED_REASON)
                else:
                    scored = list(zip(rerank_candidates, result.scores, strict=True))
                    order = {chunk_id: index for index, chunk_id in enumerate(candidates)}
                    scored.sort(key=lambda item: (-item[1], order[item[0].chunk_id]))
                    ordered = tuple(item[0].chunk_id for item in scored)
                    ranking_source = "jev"
            self.recorder.mark("jev", jev_started)

        if self.recorder.capture_ranking:
            # Chụp trước Bước cấu trúc pháp lý, đúng thứ tự Jev/RRF đã dùng để chọn bằng chứng.
            self.recorder.ranking = ordered[:MAX_EVIDENCE_COUNT]
            self.recorder.ranking_source = ranking_source

        for reason in reasons:
            self.recorder.add_degraded(reason)
        self._ordered_candidates = ordered[: self.deps.pipeline.retrieval.evidence_count]
        return {
            "retrieval": retrieval,
            "rerank": RerankOutcome(
                degraded=self.recorder.degraded,
                degraded_reasons=tuple(self.recorder.degraded_reasons),
            ),
            "degraded": self.recorder.degraded,
            "degraded_reasons": tuple(self.recorder.degraded_reasons),
        }

    async def legal_structure(self, state: GraphState) -> dict[str, object]:
        analysis = state.get("analyzer")
        addresses = analysis.addresses if analysis is not None else ()
        outcome = self._metadata_outcome
        if outcome is None:
            if self._metadata_documents:
                metadata_ids = {document.doc_id for document in self._metadata_documents}
                metadata_addresses = tuple(
                    address
                    for address in addresses
                    if any(doc_id in metadata_ids for doc_id in address.resolved_doc_ids)
                )
                loaded_addresses = tuple(address for address in addresses if address not in metadata_addresses)
                evidence_outcome = await self._structure.run(self._ordered_candidates, loaded_addresses)
                metadata_outcome = await self._structure.run((), metadata_addresses)
                outcome = _merge_structure_outcomes(evidence_outcome, metadata_outcome)
            else:
                outcome = await self._structure.run(self._ordered_candidates, addresses)

        self.recorder.metadata_only = self.recorder.metadata_only or outcome.metadata_branch

        if outcome.metadata_only:
            document = self._metadata_documents[0] if self._metadata_documents else None
            if document is None:
                raise TurnError("loi_he_thong", MESSAGE_ERROR)
            answer = build_metadata_only_answer(document.status_note, label=document.label)
            self.recorder.status = "answer"
            self.emit(
                "answer",
                {"text": answer.normalized_text, "status": "answer", "degraded": self.recorder.degraded, "loi": []},
            )
            return {
                "status": "answer",
                "chunks": (),
                "metadata_only": True,
                "citation": answer,
            }

        if not outcome.chunks:
            return self._refusal("khong_dat_cong")

        chunks: tuple[EvidenceChunk, ...] = outcome.chunks

        self.emit(
            "evidence",
            {
                "chunks": [chunk.to_wire_dict() for chunk in chunks],
                "ghi_chu": _unique_notes(chunks),
                "degraded": self.recorder.degraded,
                "degraded_reason": self.recorder.degraded_reasons[0] if self.recorder.degraded_reasons else None,
            },
        )
        return {
            "chunks": chunks,
            "allowed_repealed_chunk_ids": outcome.allowed_repealed_chunk_ids,
            "metadata_only": outcome.metadata_branch,
        }

    async def generate(self, state: GraphState) -> dict[str, object]:
        attempt = int(state.get("attempt", 1))
        retry = attempt > 1
        chunks = state.get("chunks", ())
        previous = state.get("citation")
        previous_errors: tuple[CheckErrorData, ...] = ()
        if retry and previous is not None:
            previous_errors = (*previous.hard_errors, *previous.soft_errors)
        self.emit(
            "generating",
            {"lan": attempt, "retry": retry, "loi": _error_wire(previous_errors)},
        )

        timeout = self._generator_timeout(attempt)
        documents = self._guards()
        started = self.clock()
        try:
            async with asyncio.timeout(timeout):
                if retry and previous is not None:
                    result = await self._billable(
                        lambda: self.deps.llm_client.complete(
                            build_retry_messages(
                                self.question,
                                chunks,
                                previous.normalized_text,
                                previous_errors,
                                documents=documents,
                            ),
                            model=self.deps.settings.generator_model,
                            reasoning_effort=self.deps.pipeline.generator.reasoning_effort,
                            max_tokens=GENERATOR_MAX_TOKENS,
                            timeout_seconds=timeout,
                        )
                    )
                else:
                    result = await self._billable(
                        lambda: generate_answer(
                            self.deps.llm_client,
                            self.question,
                            chunks,
                            settings=self.deps.settings,
                            pipeline=self.deps.pipeline,
                            timeout_seconds=timeout,
                            documents=documents,
                        )
                    )
        except TimeoutError as exc:
            raise TurnError("timeout", MESSAGE_TIMEOUT) from exc
        except ProviderError as exc:
            raise TurnError(exc.reason, MESSAGE_ERROR) from exc

        self.recorder.mark("generator_retry" if retry else "generator", started)
        self.recorder.add_generation(result, attempt)
        return {"answer_text": result.text, "attempt": attempt}

    async def citation_check(self, state: GraphState) -> dict[str, object]:
        attempt = int(state.get("attempt", 1))
        self.emit("checking", {"lan": attempt})
        started = self.clock()
        outcome = check_citations(
            str(state.get("answer_text", "")),
            state.get("chunks", ()),
            allowed_repealed_chunk_ids=state.get("allowed_repealed_chunk_ids", ()),
        )
        self.recorder.mark("check_retry" if attempt > 1 else "check", started)

        if outcome.abstained:
            return {
                **self._refusal("khong_dat_cong"),
                "citation": outcome,
                "answer_text": outcome.normalized_text,
            }

        if (
            (outcome.hard_errors or outcome.soft_errors)
            and attempt <= self.deps.pipeline.generator.max_regenerations
            and self.recorder.remaining() - RETRY_RESERVE_SECONDS >= MIN_RETRY_BUDGET_SECONDS
        ):
            # ADR-0003: lần 1 hễ còn lỗi (nặng hoặc mềm) đều được sinh lại; chỉ sau lần 2
            # mới phân tầng refusal (nặng) / answer_warning (mềm).
            return {
                "citation": outcome,
                "answer_text": outcome.normalized_text,
                "attempt": attempt + 1,
                "status": "retry",
            }

        if outcome.hard_errors:
            return {
                **self._refusal("khong_dat_cong"),
                "citation": outcome,
                "answer_text": outcome.normalized_text,
            }

        status = "answer_warning" if outcome.soft_errors else "answer"
        self.recorder.status = status
        self.emit(
            "answer",
            {
                "text": outcome.normalized_text,
                "status": status,
                "degraded": self.recorder.degraded,
                "loi": _error_wire(outcome.soft_errors),
            },
        )
        return {
            "citation": outcome,
            "answer_text": outcome.normalized_text,
            "status": status,
        }

    def _refusal(self, reason: str) -> dict[str, object]:
        self.recorder.status = "refusal"
        self.emit("refusal", {"text": "", "status": "refusal", "reason": reason})
        return {"status": "refusal", "refusal_reason": reason}

    # -- đồ thị ---------------------------------------------------------------

    def build_graph(self):
        builder = StateGraph(GraphState)
        builder.add_node("analyze", self.analyze)
        builder.add_node("retrieve_and_rerank", self.retrieve_and_rerank)
        builder.add_node("legal_structure", self.legal_structure)
        builder.add_node("generate", self.generate)
        builder.add_node("citation_check", self.citation_check)
        builder.set_entry_point("analyze")
        builder.add_conditional_edges("analyze", _after_analyze)
        builder.add_edge("retrieve_and_rerank", "legal_structure")
        builder.add_conditional_edges("legal_structure", _after_structure)
        builder.add_edge("generate", "citation_check")
        builder.add_conditional_edges("citation_check", _after_check)
        return builder.compile()


def _after_analyze(state: GraphState) -> str:
    if state.get("status") in {"xa_giao", "refusal", "answer"}:
        return END
    return "retrieve_and_rerank"


def _after_structure(state: GraphState) -> str:
    if state.get("status") in {"refusal", "answer"}:
        return END
    return "generate"


def _after_check(state: GraphState) -> str:
    return "generate" if state.get("status") == "retry" else END


def _error_of(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, TurnError):
        return exc.reason, exc.message
    if isinstance(exc, ProviderError):
        return exc.reason, MESSAGE_ERROR
    if isinstance(exc, TimeoutError):
        return "timeout", MESSAGE_TIMEOUT
    return "loi_he_thong", MESSAGE_ERROR


@dataclass
class _TurnOutcome:
    """Lý do lượt kết thúc (nếu có), chuyển cho callback `on_finished` cùng `status`."""

    reason: str | None = None


async def stream_turn(
    *,
    question: str,
    context: ChatContext,
    dependencies: TurnDependencies,
    trace_id: int,
    clock: Callable[[], float] = time.monotonic,
    on_finished: FinishedCallback | None = None,
) -> AsyncIterator[SseFrame]:
    """Chạy đồ thị và phát `SseFrame` ngay khi node đẩy vào queue.

    `recorder.events` chỉ ghi frame **đã phát** (append ngay trước `yield`) nên replay không
    chứa frame còn nằm trong queue lúc client ngắt. Sau khi consumer kết thúc,
    `on_finished(recorder, status, reason)` chạy đúng một lần trong task nền shielded; lượt
    hoàn tất bình thường (kể cả đóng ngay sau `done`) giữ nguyên kết quả cuối, còn ngắt giữa
    lượt thì huỷ provider và bàn giao `error`/`client_cancelled`.
    """
    queue: asyncio.Queue[object] = asyncio.Queue()
    recorder = TurnRecorder(
        started=clock(),
        deadline_seconds=dependencies.pipeline.turn.deadline_seconds,
        clock=clock,
        capture_ranking=dependencies.settings.eval_trace_ranking,
    )
    runner = _TurnRunner(
        question=question,
        context=context,
        dependencies=dependencies,
        recorder=recorder,
        emit=queue.put_nowait,
        clock=clock,
    )
    finalizer = _Finalizer(on_finished, recorder)
    outcome = _TurnOutcome()
    task = asyncio.create_task(_execute(runner, recorder, outcome, question, context, trace_id, queue))
    done_seen = False

    try:
        while True:
            item = await queue.get()
            if not isinstance(item, SseFrame):
                break
            recorder.events.append((item.event, item.data))
            if item.event == "done":
                done_seen = True
            yield item
    finally:
        # Consumer có thể đóng ngay sau frame `done` (frontend `break`); lúc đó lượt đã xong,
        # phải chờ task tự kết thúc thay vì huỷ nhầm. Ngắt giữa lượt thì huỷ model ngay.
        if not task.done():
            if not done_seen:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if not done_seen:
            recorder.status = "error"
            outcome.reason = CLIENT_CANCELLED_REASON
        finalizer.schedule(status=recorder.status, reason=outcome.reason)
        if done_seen:
            await finalizer.wait()


async def drain_background_tasks() -> None:
    """Chờ mọi lần bàn giao lượt nền xong trước khi đóng pool lúc shutdown."""
    while _BACKGROUND_TASKS:
        await asyncio.gather(*tuple(_BACKGROUND_TASKS), return_exceptions=True)


async def _execute(
    runner: _TurnRunner,
    recorder: TurnRecorder,
    outcome: _TurnOutcome,
    question: str,
    context: ChatContext,
    trace_id: int,
    queue: asyncio.Queue[object],
) -> None:
    try:
        if len(question) > MAX_QUESTION_CHARS:
            runner.emit("refusal", {"text": "", "status": "refusal", "reason": "vuot_tran_do_dai"})
            recorder.status = "refusal"
        else:
            graph = runner.build_graph()
            async with asyncio.timeout(runner.deps.pipeline.turn.deadline_seconds):
                await graph.ainvoke(
                    {
                        "question": question,
                        "history": context.history,
                        "context": context,
                        "attempt": 1,
                        "degraded": False,
                        "degraded_reasons": (),
                        "metadata_only": False,
                    }
                )
            if recorder.status not in TERMINAL_STATUSES:
                recorder.status = "error"
        queue.put_nowait(done_frame(recorder.status, trace_id, context.conversation_id))
    except asyncio.CancelledError:
        recorder.status = "error"
        outcome.reason = CLIENT_CANCELLED_REASON
        raise
    except Exception as exc:
        reason, message = _error_of(exc)
        outcome.reason = reason
        recorder.status = "error"
        runner.emit("error", {"message": message, "reason": reason})
        queue.put_nowait(done_frame("error", trace_id, context.conversation_id))
    finally:
        recorder.total_ms = recorder.elapsed_ms()
        queue.put_nowait(_END)


def done_frame(status: str, trace_id: int, conversation_id: int | None) -> SseFrame:
    """Frame `done` cuối lượt; `conversation_id` chỉ xuất hiện khi lượt thuộc hội thoại."""
    data: dict[str, object] = {"status": status, "trace_id": trace_id}
    if conversation_id is not None:
        data["conversation_id"] = conversation_id
    return SseFrame(event="done", data=data)


async def load_doc_aliases(pool: AsyncConnectionPool) -> AliasMap:
    """Đọc bảng `doc_aliases` một lần lúc khởi động để tiêm cho Analyzer."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT alias, doc_id FROM doc_aliases")
        rows = await cur.fetchall()
    return build_alias_map((str(row[0]), str(row[1])) for row in rows)
