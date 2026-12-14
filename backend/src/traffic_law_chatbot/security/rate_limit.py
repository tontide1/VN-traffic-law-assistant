"""Giới hạn tần suất trong RAM bằng cửa sổ trượt; mất khi restart là chấp nhận (ADR-0008)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from traffic_law_chatbot.security.clock import Clock

LOGIN_PAIR_LIMIT = 5
LOGIN_PAIR_WINDOW = timedelta(minutes=15)
LOGIN_IP_LIMIT = 20
LOGIN_IP_WINDOW = timedelta(hours=1)
REGISTER_IP_LIMIT = 10
REGISTER_IP_WINDOW = timedelta(hours=1)
PASSWORD_CHANGE_LIMIT = 5
PASSWORD_CHANGE_WINDOW = timedelta(minutes=15)

# Chặn bộ nhớ phình theo số định danh từng gặp; vượt ngưỡng thì dọn key cũ trước.
MAX_RATE_LIMIT_KEYS = 50_000


@dataclass(frozen=True, slots=True)
class Reservation:
    """Một lượt đã chiếm chỗ trong cửa sổ; trả lại nếu thao tác thành công."""

    key: str
    token: int


class RateLimiter:
    """Một process uvicorn nên chỉ cần bộ đếm trong bộ nhớ, không Redis (ADR-0009)."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._events: dict[str, deque[tuple[datetime, int]]] = {}
        self._next_token = 0

    def _events_in_window(self, key: str, window: timedelta) -> deque[tuple[datetime, int]] | None:
        events = self._events.get(key)
        if events is None:
            return None
        cutoff = self._clock.now() - window
        while events and events[0][0] <= cutoff:
            events.popleft()
        if not events:
            # Key rỗng bị xoá để bộ nhớ không phình theo số định danh từng gặp.
            del self._events[key]
            return None
        return events

    def _append(self, key: str, window: timedelta) -> Reservation:
        events = self._events_in_window(key, window)
        if events is None:
            events = self._events.setdefault(key, deque())
        self._next_token += 1
        reservation = Reservation(key=key, token=self._next_token)
        events.append((self._clock.now(), reservation.token))
        self._evict_if_needed()
        return reservation

    def allowed(self, key: str, limit: int, window: timedelta) -> bool:
        events = self._events_in_window(key, window)
        return events is None or len(events) < limit

    def reserve(self, key: str, limit: int, window: timedelta) -> Reservation | None:
        """Chiếm một chỗ **ngay bây giờ** (không có `await`) để đóng race check-rồi-ghi.

        Trả `None` khi đã đủ ngưỡng. Caller phải `release()` nếu thao tác thành công,
        giữ nguyên reservation nếu thất bại.
        """
        if not self.allowed(key, limit, window):
            return None
        return self._append(key, window)

    def release(self, reservation: Reservation) -> None:
        """Trả lại đúng lượt đã chiếm; an toàn nếu reservation đã bị dọn."""
        events = self._events.get(reservation.key)
        if events is None:
            return
        for index, (_, token) in enumerate(events):
            if token == reservation.token:
                del events[index]
                break
        if not events:
            self._events.pop(reservation.key, None)

    def record(self, key: str, window: timedelta) -> None:
        self._append(key, window)

    def reset(self, key: str) -> None:
        self._events.pop(key, None)

    def clear(self) -> None:
        self._events.clear()

    def _evict_if_needed(self) -> None:
        if len(self._events) <= MAX_RATE_LIMIT_KEYS:
            return
        now = self._clock.now()
        for key, events in tuple(self._events.items()):
            if not events or events[-1][0] < now - timedelta(hours=1):
                self._events.pop(key, None)
        while len(self._events) > MAX_RATE_LIMIT_KEYS:
            oldest_key = next(iter(self._events))
            self._events.pop(oldest_key, None)
