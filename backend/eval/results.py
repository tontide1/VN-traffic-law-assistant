"""Kiểu kết quả một lượt chạy đánh giá, một Lượt hỏi và điểm giám khảo độc lập."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

RunMode = Literal["retrieval", "e2e"]
HieuLucValue = Literal["con_hieu_luc", "bi_sua_doi", "bi_bai_bo"]

# Lượt bị Budget Guard chặn (SSE phát `refusal` + lý do này) không phải câu trả lời chất lượng.
BUDGET_REFUSAL_REASON = "vuot_ngan_sach"
# `error` (provider/hạ tầng/thiếu trace) và `budget` là lỗi đo, không phải quan sát chất lượng.
FAILURE_STATUSES = frozenset({"error", "budget"})


@dataclass(frozen=True, slots=True)
class JudgeScore:
    """Điểm 0..1 của giám khảo độc lập cho một câu trả lời."""

    correctness: float
    faithfulness: float
    reason: str = ""
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class JudgeOutcome:
    """Kết quả một lần chấm: điểm (nếu hợp lệ) và chi phí đã phát sinh.

    `cost_usd=None` nghĩa là không xác định được chi phí (provider không trả `usage.cost`):
    lần chạy phải dừng để đối soát, không được coi là 0.
    """

    score: JudgeScore | None
    cost_usd: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """Đoạn trích cuối cùng đưa cho bộ sinh, kèm trạng thái hiệu lực để chấm cổng bãi bỏ."""

    chunk_id: str
    n: int
    hieu_luc: HieuLucValue = "con_hieu_luc"
    text: str = ""


@dataclass(frozen=True, slots=True)
class TurnRun:
    """Một Lượt hỏi đã phát, kèm số liệu đọc từ trace đã chốt sổ của chính lượt đó."""

    status: str
    evidence: tuple[EvidenceRef, ...] = ()
    cited_chunk_ids: tuple[str, ...] = ()
    answer_text: str = ""
    latency_ms: int | None = None
    cost_usd: float | None = None
    trace_id: int | None = None
    refusal_reason: str | None = None
    warnings: tuple[str, ...] = ()
    # `None` = chưa thu được thứ hạng (khác danh sách rỗng đã quan sát).
    ranked_candidates: tuple[str, ...] | None = None
    ranking_source: str | None = None
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.status in FAILURE_STATUSES or bool(self.error)


@dataclass(frozen=True, slots=True)
class CaseRun:
    """Kết quả một ca; các trường cấp ca là **lượt cuối** (lượt được chấm chất lượng).

    `turns` giữ mọi Lượt hỏi đã phát để đo độ trễ/chi phí online và kiểm cổng bãi bỏ trên cả
    lượt giữa (ADR-0010). Chế độ `retrieval` dựng `CaseRun` không có `turns`, nên các thuộc
    tính `turn_views()` tự suy ra một lượt từ chính các trường cấp ca.
    """

    case_id: str
    mode: RunMode
    status: str = "error"
    ranked_candidates: tuple[str, ...] | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    cited_chunk_ids: tuple[str, ...] = ()
    answer_text: str = ""
    latency_ms: int | None = None
    cost_usd: float | None = None
    judge: JudgeScore | None = None
    judge_error: str | None = None
    judge_cost_usd: float | None = None
    refusal_reason: str | None = None
    warnings: tuple[str, ...] = ()
    ranking_source: str | None = None
    error: str | None = None
    turns: tuple[TurnRun, ...] = ()

    @property
    def answered(self) -> bool:
        return self.status in {"answer", "answer_warning"} and not self.error

    @property
    def failed(self) -> bool:
        """Lỗi đo (provider/hạ tầng/thiếu trace/ngân sách): ca thuộc diện `incomplete`."""
        return self.status in FAILURE_STATUSES or bool(self.error)

    @property
    def is_genuine_refusal(self) -> bool:
        """Từ chối/xã giao đã phát — khác `error`/`budget` và khác ca ngoài phạm vi (do nhãn quyết định)."""
        return self.status in {"refusal", "xa_giao"}

    @property
    def judge_billed(self) -> bool:
        return self.judge is not None or self.judge_error is not None

    def turn_views(self) -> tuple[TurnRun, ...]:
        if self.turns:
            return self.turns
        return (
            TurnRun(
                status=self.status,
                evidence=self.evidence,
                cited_chunk_ids=self.cited_chunk_ids,
                answer_text=self.answer_text,
                latency_ms=self.latency_ms,
                cost_usd=self.cost_usd,
                refusal_reason=self.refusal_reason,
                warnings=self.warnings,
                ranked_candidates=self.ranked_candidates,
                ranking_source=self.ranking_source,
                error=self.error,
            ),
        )
