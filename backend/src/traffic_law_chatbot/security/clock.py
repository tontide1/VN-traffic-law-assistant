"""Đồng hồ tiêm được cho TTL phiên, rate limit, quota và ngân sách (ADR-0009)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """Nguồn thời gian UTC; test thay bằng `FakeClock` để điều khiển cửa sổ thời gian."""

    def now(self) -> datetime:
        """Thời điểm hiện tại, luôn có timezone UTC."""
        ...


class SystemClock:
    """Đồng hồ hệ thống dùng ở production."""

    def now(self) -> datetime:
        return datetime.now(UTC)
