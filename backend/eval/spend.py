"""Hạch toán chi phí của một lần chạy `e2e` (ADR-0010).

Tách **chi phí online** của pipeline khỏi **tổng chi phí eval** (cộng cả lệnh chấm giám khảo,
kể cả lần chấm không lấy được điểm hợp lệ). Trước mỗi lệnh chat hoặc lệnh chấm, CLI kiểm chi
tiêu còn lại so với một khoản dự phòng; không đủ hoặc không xác định được chi phí thì dừng.

Đây là khoá cục bộ của harness, **không** thay Budget Guard theo ngày của ADR-0008. Giới hạn
chi tiêu của khoá OpenRouter chỉ chặn yêu cầu mới, không bảo đảm chi phí lệnh đang chạy.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SpendLedger:
    """Tổng chi phí đã biết + trần của lần chạy; dừng fail-closed khi chi phí không xác định."""

    limit_usd: float
    chat_reserve_usd: float
    judge_reserve_usd: float
    online_usd: float = 0.0
    judge_usd: float = 0.0
    halt_reason: str | None = None

    @property
    def total_usd(self) -> float:
        return self.online_usd + self.judge_usd

    @property
    def remaining_usd(self) -> float:
        return self.limit_usd - self.total_usd

    @property
    def halted(self) -> bool:
        return self.halt_reason is not None

    def can_start_chat(self) -> bool:
        return self._can_start(self.chat_reserve_usd, "lượt chat")

    def can_start_judge(self) -> bool:
        return self._can_start(self.judge_reserve_usd, "lượt chấm")

    def record_online(self, cost_usd: float | None) -> None:
        """Cộng chi phí pipeline của một Lượt hỏi; `None` ⇒ dừng để đối soát."""
        if cost_usd is None:
            self.halt_reason = self.halt_reason or "không xác định được chi phí một Lượt hỏi (thiếu trace/cost)"
            return
        self.online_usd += cost_usd

    def record_judge(self, cost_usd: float | None) -> None:
        """Cộng chi phí một lệnh chấm; lần chấm hỏng điểm vẫn có thể đã phát sinh phí."""
        if cost_usd is None:
            self.halt_reason = self.halt_reason or "không xác định được chi phí lệnh chấm giám khảo"
            return
        self.judge_usd += cost_usd

    def _can_start(self, reserve_usd: float, label: str) -> bool:
        if self.halt_reason is not None:
            return False
        if self.remaining_usd < reserve_usd:
            self.halt_reason = (
                f"không đủ ngân sách cho {label}: còn ${self.remaining_usd:.4f} < dự phòng ${reserve_usd:.4f}"
            )
            return False
        return True
