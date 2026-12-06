"""Đồ thị LangGraph, phát SSE ngay khi chạy và hạch toán `traces` hai pha (P3-01, P3-08).

Mỗi lượt dựng một `StateGraph` ngắn (`analyze -> retrieve_and_rerank -> legal_structure ->
generate -> citation_check`) với closure mang theo provider, ngân sách thời gian và hàng đợi
SSE. Node đẩy `SseFrame` vào queue ngay tại thời điểm phát; `stream_turn` chuyển queue thành
async iterator để `StreamingResponse` không phải chờ cả đồ thị.

Quy ước quan trọng:

* Câu hỏi > 500 ký tự trả `refusal(vuot_tran_do_dai)` trước khi vào đồ thị (không phát
  `analyzing`).
* Quyết định sinh lại dựa trên `attempt` + `hard_errors`, **không** dựa trên
  `CitationCheckOutcome.status` (status `answer_warning` xuất hiện cả khi lần 1 còn lỗi nặng).
* `detail.metadata_only` lấy từ `StructureOutcome.metadata_branch`; nhánh metadata không có
  nguồn cấp điều (`82/2024`) trả câu tất định với `chunks=()` và không phát `retrieving`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from langgraph.graph import END, StateGraph
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import MAX_QUESTION_CHARS, PipelineConfig, Settings
from traffic_law_chatbot.db.traces import TraceRepository
from traffic_law_chatbot.db.vector import VectorStore
from traffic_law_chatbot.pipeline.analyzer import QuestionTooLongError, analyze_question
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.generator import (
    GENERATOR_MAX_TOKENS,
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
    LLMClient,
    LLMResult,
    RerankCandidate,
    Usage,
)
from traffic_law_chatbot.retrieval.hybrid import hybrid_retrieve
from traffic_law_chatbot.retrieval.ports import DocumentSearch
from traffic_law_chatbot.retrieval.structure import LegalStructureStep, StructureOutcome

# Trần thời gian tĩnh của spec §4.4; giá trị chạy thực luôn là min(cấu hình, remaining - reserve).
ANALYZER_CAP_SECONDS = 3.5
EMBEDDING_CAP_SECONDS = 2.3
RERANK_CAP_SECONDS = 2.0
GENERATOR_CAP_SECONDS = 8.0
RETRY_CAP_SECONDS = 7.6
GENERAL_RESERVE_SECONDS = 8.8
GENERATOR_RESERVE_SECONDS = 8.4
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
    traces: TraceRepository


@dataclass(frozen=True, slots=True)
class _MetadataDocument:
    doc_id: str
    label: str
    status: str
    status_note: str
    loaded: bool


@dataclass(frozen=True, slots=True)
class _GuardedEvidenceChunk(EvidenceChunk):
    """Carrier `documents.loaded=false` cho khối `CẢNH BÁO KHO` của Generator.

    `EvidenceChunk` là frozen+slots nên không thể gắn thuộc tính sau khi tạo; dataclass con
    giữ nguyên 14 trường wire và thêm đúng bốn trường mà `_unloaded_documents()` duck-type.
    """

    loaded: bool = False
    label: str = ""
    status: str = ""
    status_note: str = ""


def _usage_dict(usage: Usage, cost: float) -> dict[str, object]:
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cost": round(float(cost), 6),
        "prompt_tokens_details": {"cached_tokens": usage.cached_tokens},
        "completion_tokens_details": {"reasoning_tokens": usage.reasoning_tokens},
    }


def _guard_chunk(chunk: EvidenceChunk, document: _MetadataDocument) -> _GuardedEvidenceChunk:
    return _GuardedEvidenceChunk(
        n=chunk.n,
        chunk_id=chunk.chunk_id,
        dia_chi=chunk.dia_chi,
        noi_dung=chunk.noi_dung,
        doc_id=chunk.doc_id,
        check_text=chunk.check_text,
        so_hieu=chunk.so_hieu,
        loai_van_ban=chunk.loai_van_ban,
        nhan=chunk.nhan,
        dieu=chunk.dieu,
        khoan=chunk.khoan,
        diem=chunk.diem,
        hieu_luc=chunk.hieu_luc,
        ngay_hieu_luc=chunk.ngay_hieu_luc,
        ghi_chu=chunk.ghi_chu,
        loaded=document.loaded,
        label=document.label,
        status=document.status,
        status_note=document.status_note,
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
    jev_cost: float = 0.0
    generations: list[dict[str, object]] = field(default_factory=list)
    degraded_reasons: list[str] = field(default_factory=list)
    metadata_only: bool = False
    status: str = "error"
    intent: str | None = None
    cost_unknown: bool = False
    total_ms: int | None = None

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

    def add_analyzer(self, output: AnalyzerOutput) -> None:
        self.analyzer_usage = output.usage
        self.analyzer_cost = output.cost_usd
        self.analyzer_fallback = output.fallback_used
        self.intent = output.intent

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
        return {
            "ms": {**self.ms, "total": total_ms},
            "analyzer": {
                "usage": _usage_dict(self.analyzer_usage, self.analyzer_cost),
                "fallback_used": self.analyzer_fallback,
                "intent": self.intent,
            },
            "jev": {"cost_usd": round(self.jev_cost, 6)},
            "generations": list(self.generations),
            "chi_phi": {
                "total_usd": round(self.total_cost(), 6),
                "cost_unknown": self.cost_unknown,
            },
            "degraded_reasons": list(self.degraded_reasons),
            "metadata_only": self.metadata_only,
        }


class _Finalizer:
    """Ghi `finalize_trace` đúng một lần trong task nền shielded."""

    def __init__(self, repository: TraceRepository, trace_id: int, recorder: TurnRecorder) -> None:
        self._repository = repository
        self._trace_id = trace_id
        self._recorder = recorder
        self._scheduled = False
        self._task: asyncio.Task[None] | None = None

    def schedule(self, *, status: str, reason: str | None = None) -> None:
        if self._scheduled:
            return
        self._scheduled = True
        detail = self._recorder.build_detail()
        if reason is not None:
            detail["reason"] = reason
        latency_ms = self._recorder.total_ms or self._recorder.elapsed_ms()
        cost_usd = self._recorder.total_cost()

        async def write() -> None:
            await asyncio.shield(
                self._repository.finalize_trace(
                    self._trace_id,
                    status=status,
                    intent=self._recorder.intent,
                    degraded=self._recorder.degraded,
                    cost_usd=cost_usd,
                    latency_ms=latency_ms,
                    detail=detail,
                )
            )

        task = asyncio.create_task(write())
        self._task = task
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_finish_background_task)

    async def wait(self) -> None:
        """Chờ lần ghi trace hoàn tất khi stream kết thúc bình thường.

        Lỗi DB ở bước này không được phá hợp đồng SSE đã hoàn tất (`done` đã phát); chỉ nuốt
        lỗi để không ném ra sau khi stream đóng.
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
    if not task.cancelled():
        # Lấy exception để asyncio không báo "Task exception was never retrieved".
        task.exception()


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
        self._metadata_document: _MetadataDocument | None = None
        self._ordered_candidates: tuple[str, ...] = ()

    def emit(self, event: SseEventName, data: dict[str, object]) -> None:
        self._emit_frame(SseFrame(event=event, data=data))

    # -- ngân sách động --------------------------------------------------------

    def _step_timeout(self, cap: float) -> float:
        return max(0.05, min(cap, self.recorder.remaining() - GENERAL_RESERVE_SECONDS))

    def _generator_timeout(self, attempt: int) -> float:
        if attempt <= 1:
            return max(0.05, min(GENERATOR_CAP_SECONDS, self.recorder.remaining() - GENERATOR_RESERVE_SECONDS))
        return max(0.05, min(RETRY_CAP_SECONDS, self.recorder.remaining() - RETRY_RESERVE_SECONDS))

    # -- dữ liệu phụ -----------------------------------------------------------

    async def _probe_metadata(
        self, addresses: Sequence[LegalAddress]
    ) -> tuple[StructureOutcome, _MetadataDocument] | None:
        doc_ids = tuple(dict.fromkeys(doc_id for address in addresses for doc_id in address.resolved_doc_ids))
        if not doc_ids:
            return None
        async with self.deps.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_DOCUMENTS_SQL, (list(doc_ids),))
            rows = await cur.fetchall()
        metadata_rows = [row for row in rows if not row["loaded"]]
        if not metadata_rows:
            return None
        document = _MetadataDocument(**metadata_rows[0])
        try:
            async with asyncio.timeout(self._step_timeout(ANALYZER_CAP_SECONDS)):
                outcome = await self._structure.run((), addresses)
        except TimeoutError as exc:
            raise TurnError("timeout", MESSAGE_TIMEOUT) from exc
        return outcome, document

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
            async with asyncio.timeout(self._step_timeout(ANALYZER_CAP_SECONDS)):
                output = await analyze_question(
                    self.question,
                    history=self.context.history,
                    alias_map=self.deps.alias_map,
                    decision_client=self.deps.decision_client,
                    llm_client=self.deps.llm_client,
                    pipeline=self.deps.pipeline,
                    settings=self.deps.settings,
                    clock=self.clock,
                )
        except QuestionTooLongError:
            self.recorder.mark("analyzer", started)
            return self._refusal("vuot_tran_do_dai")
        except TimeoutError as exc:
            raise TurnError("timeout", MESSAGE_TIMEOUT) from exc
        except ProviderError as exc:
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

        metadata = await self._probe_metadata(output.addresses)
        if metadata is None:
            return {"analyzer": output}

        outcome, document = metadata
        if outcome.metadata_only:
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
        self._metadata_document = document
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
            async with asyncio.timeout(self._step_timeout(EMBEDDING_CAP_SECONDS)):
                retrieval = await retrieve(self.deps.embedding_client)
        except TimeoutError:
            # Dense quá hạn bị cắt theo thứ tự ưu tiên của spec; BM25 trong RAM vẫn chạy và
            # `hybrid_retrieve` tự thêm `dense_khong_kha_dung` như một lần suy giảm.
            retrieval = await retrieve(_UnavailableEmbedding())
        self.recorder.mark("retrieval", started)

        reasons = list(retrieval.degraded_reasons)
        candidates = tuple(retrieval.candidates)
        ordered = candidates[: self.deps.pipeline.retrieval.evidence_count]
        if candidates:
            texts = await self._candidate_texts(candidates)
            rerank_candidates = [
                RerankCandidate(chunk_id=chunk_id, text=texts.get(chunk_id, "")) for chunk_id in candidates
            ]
            jev_started = self.clock()
            try:
                async with asyncio.timeout(self._step_timeout(RERANK_CAP_SECONDS)):
                    result = await self.deps.decision_client.rerank(self.question, rerank_candidates)
            except Exception:
                reasons.append(RERANK_DEGRADED_REASON)
            else:
                if len(result.scores) != len(candidates):
                    reasons.append(RERANK_DEGRADED_REASON)
                else:
                    scored = list(zip(rerank_candidates, result.scores, strict=True))
                    order = {chunk_id: index for index, chunk_id in enumerate(candidates)}
                    scored.sort(key=lambda item: (-item[1], order[item[0].chunk_id]))
                    ordered = tuple(item[0].chunk_id for item in scored)[: self.deps.pipeline.retrieval.evidence_count]
                    self.recorder.jev_cost += result.cost_usd
                    self.recorder.cost_unknown = self.recorder.cost_unknown or result.cost_unknown
            self.recorder.mark("jev", jev_started)

        for reason in reasons:
            self.recorder.add_degraded(reason)
        self._ordered_candidates = tuple(ordered)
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
            outcome = await self._structure.run(self._ordered_candidates, addresses)

        self.recorder.metadata_only = self.recorder.metadata_only or outcome.metadata_branch

        if outcome.metadata_only:
            document = self._metadata_document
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
        if outcome.metadata_branch and self._metadata_document is not None:
            chunks = tuple(_guard_chunk(chunk, self._metadata_document) for chunk in chunks)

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
        started = self.clock()
        try:
            async with asyncio.timeout(timeout):
                if retry and previous is not None:
                    result = await self.deps.llm_client.complete(
                        build_retry_messages(
                            self.question,
                            chunks,
                            previous.normalized_text,
                            previous_errors,
                        ),
                        model=self.deps.settings.generator_model,
                        reasoning_effort=self.deps.pipeline.generator.reasoning_effort,
                        max_tokens=GENERATOR_MAX_TOKENS,
                        timeout_seconds=timeout,
                    )
                else:
                    result = await generate_answer(
                        self.deps.llm_client,
                        self.question,
                        chunks,
                        settings=self.deps.settings,
                        pipeline=self.deps.pipeline,
                        timeout_seconds=timeout,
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
            outcome.hard_errors
            and attempt <= self.deps.pipeline.generator.max_regenerations
            and self.recorder.remaining() - RETRY_RESERVE_SECONDS >= MIN_RETRY_BUDGET_SECONDS
        ):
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


async def stream_turn(
    *,
    question: str,
    context: ChatContext,
    dependencies: TurnDependencies,
    trace_id: int,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[SseFrame]:
    """Chạy đồ thị và phát `SseFrame` ngay khi node đẩy vào queue.

    Khi consumer đóng iterator (client ngắt SSE), task pipeline bị huỷ và trace vẫn được ghi
    trong task nền shielded với `status="error"`, `detail.reason="client_cancelled"`.
    """
    queue: asyncio.Queue[object] = asyncio.Queue()
    recorder = TurnRecorder(
        started=clock(),
        deadline_seconds=dependencies.pipeline.turn.deadline_seconds,
        clock=clock,
    )
    runner = _TurnRunner(
        question=question,
        context=context,
        dependencies=dependencies,
        recorder=recorder,
        emit=queue.put_nowait,
        clock=clock,
    )
    finalizer = _Finalizer(dependencies.traces, trace_id, recorder)
    task = asyncio.create_task(_execute(runner, recorder, finalizer, question, context, trace_id, queue))

    try:
        while True:
            item = await queue.get()
            if item is _END:
                await finalizer.wait()
                break
            yield item  # type: ignore[misc]
    finally:
        if not task.done():
            task.cancel()
            finalizer.schedule(status="error", reason=CLIENT_CANCELLED_REASON)


async def _execute(
    runner: _TurnRunner,
    recorder: TurnRecorder,
    finalizer: _Finalizer,
    question: str,
    context: ChatContext,
    trace_id: int,
    queue: asyncio.Queue[object],
) -> None:
    failure: tuple[str, str] | None = None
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
        queue.put_nowait(_done_frame(recorder.status, trace_id, context.conversation_id))
    except asyncio.CancelledError:
        recorder.status = "error"
        failure = (CLIENT_CANCELLED_REASON, "client_cancelled")
        raise
    except Exception as exc:
        failure = _error_of(exc)
        recorder.status = "error"
        runner.emit("error", {"message": failure[1], "reason": failure[0]})
        queue.put_nowait(_done_frame("error", trace_id, context.conversation_id))
    finally:
        recorder.total_ms = recorder.elapsed_ms()
        finalizer.schedule(status=recorder.status, reason=failure[0] if failure else None)
        queue.put_nowait(_END)


def _done_frame(status: str, trace_id: int, conversation_id: int | None) -> SseFrame:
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
