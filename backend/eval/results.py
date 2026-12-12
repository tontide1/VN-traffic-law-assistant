"""Kiểu kết quả một lượt chạy đánh giá và điểm giám khảo độc lập."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

RunMode = Literal["retrieval", "e2e"]
HieuLucValue = Literal["con_hieu_luc", "bi_sua_doi", "bi_bai_bo"]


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
class EvidenceRef:
    """Đoạn trích cuối cùng đưa cho bộ sinh, kèm trạng thái hiệu lực để chấm cổng bãi bỏ."""

    chunk_id: str
    n: int
    hieu_luc: HieuLucValue = "con_hieu_luc"
    text: str = ""


@dataclass(frozen=True, slots=True)
class CaseRun:
    """Kết quả một ca. `error` khác rỗng nghĩa là ca lỗi và **không** được tính là đạt."""

    case_id: str
    mode: RunMode
    status: str = "error"
    ranked_candidates: tuple[str, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    cited_chunk_ids: tuple[str, ...] = ()
    answer_text: str = ""
    latency_ms: int | None = None
    cost_usd: float | None = None
    judge: JudgeScore | None = None
    error: str | None = None

    @property
    def answered(self) -> bool:
        return self.status in {"answer", "answer_warning"} and not self.error
