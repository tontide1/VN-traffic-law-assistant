"""Giới hạn tần suất trong RAM bằng cửa sổ trượt; mất khi restart là chấp nhận (ADR-0008)."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from traffic_law_chatbot.security.clock import Clock

LOGIN_PAIR_LIMIT = 5
LOGIN_PAIR_WINDOW = timedelta(minutes=15)
LOGIN_IP_LIMIT = 20
LOGIN_IP_WINDOW = timedelta(hours=1)
REGISTER_IP_LIMIT = 10
REGISTER_IP_WINDOW = timedelta(hours=1)


class RateLimiter:
    """Một process uvicorn nên chỉ cần bộ đếm trong bộ nhớ, không Redis (ADR-0009)."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._events: dict[str, deque[datetime]] = {}

    def _events_in_window(self, key: str, window: timedelta) -> deque[datetime] | None:
        events = self._events.get(key)
        if events is None:
            return None
        cutoff = self._clock.now() - window
        while events and events[0] <= cutoff:
            events.popleft()
        if not events:
            # Key rỗng bị xoá để bộ nhớ không phình theo số định danh từng gặp.
            del self._events[key]
            return None
        return events

    def allowed(self, key: str, limit: int, window: timedelta) -> bool:
        events = self._events_in_window(key, window)
        return events is None or len(events) < limit

    def record(self, key: str, window: timedelta) -> None:
        events = self._events_in_window(key, window)
        if events is None:
            events = self._events.setdefault(key, deque())
        events.append(self._clock.now())

    def reset(self, key: str) -> None:
        self._events.pop(key, None)

    def clear(self) -> None:
        self._events.clear()
