"""Vòng đời một lượt chat: admission, khoá quota theo principal và chốt sổ (ADR-0008).

`TurnLease` sở hữu permit toàn cục, slot principal, `trace_id`, khoản đặt giữ ngân sách và
hội thoại vừa tạo. `close()` idempotent là điểm bảo đảm duy nhất: Starlette 1.10 gửi
`http.response.start` trước khi iterate body nên generator có thể chưa chạy lần nào, vì vậy
subclass `StreamingResponse` gọi `close()` trong `finally` của `__call__`.

Thứ tự chốt sổ là **settle → finalize_trace → save_turn**, mỗi bước `try/except` riêng để lỗi
một bước không bỏ qua bước sau (P3: lỗi ghi trace không được làm mất lượt đã trả lời).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import suppress
from datetime import date
from typing import Any

from fastapi.responses import StreamingResponse
from psycopg_pool import AsyncConnectionPool
from starlette.types import Receive, Scope, Send

from traffic_law_chatbot.db.budget import settle
from traffic_law_chatbot.db.conversations import ConversationRepository
from traffic_law_chatbot.db.traces import TraceRepository
from traffic_law_chatbot.pipeline.graph import TurnRecorder
from traffic_law_chatbot.pipeline.types import SseEventName

LOGGER = logging.getLogger(__name__)

# Hằng hợp đồng (spec §2): một principal không được chiếm hết trần đồng thời toàn cục.
MAX_CONCURRENT_TURNS_PER_PRINCIPAL = 3
CLIENT_CANCELLED_REASON = "client_cancelled"

TraceEvent = tuple[SseEventName, dict[str, object]]


class PrincipalLimits:
    """Slot đồng thời theo principal và khoá quota riêng, cả hai đều nằm trong RAM.

    Khoá quota chỉ giữ từ lúc kiểm hạn mức tới khi `begin_trace` commit, không giữ qua stream,
    nên nó không thay thế giới hạn 3 slot.
    """

    def __init__(self, max_slots: int = MAX_CONCURRENT_TURNS_PER_PRINCIPAL) -> None:
        self._max_slots = max_slots
        self._active: dict[str, int] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def acquire(self, principal: str) -> bool:
        """Chiếm slot không chờ; quyết định nằm gọn trong một lượt chạy event loop."""
        active = self._active.get(principal, 0)
        if active >= self._max_slots:
            return False
        self._active[principal] = active + 1
        return True

    def release(self, principal: str) -> None:
        active = self._active.get(principal, 0)
        if active > 1:
            self._active[principal] = active - 1
            return
        self._active.pop(principal, None)
        lock = self._locks.get(principal)
        # Lock đang bị giữ thì còn người chờ bên trong: chỉ xoá khi thật sự rảnh, nếu không hai
        # lượt sau có thể cầm hai Lock khác nhau cho cùng principal.
        if lock is not None and not lock.locked():
            self._locks.pop(principal, None)

    def quota_lock(self, principal: str) -> asyncio.Lock:
        lock = self._locks.get(principal)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[principal] = lock
        return lock


class TurnLease:
    """Tài nguyên của một lượt: permit, slot, trace, reservation và hội thoại vừa tạo."""

    def __init__(
        self,
        *,
        semaphore: asyncio.Semaphore,
        principal_limits: PrincipalLimits,
        principal_key: str,
        pool: AsyncConnectionPool,
        trace_repository: TraceRepository,
        conversation_repository: ConversationRepository,
        question: str,
    ) -> None:
        self._semaphore = semaphore
        self._principal_limits = principal_limits
        self._principal_key = principal_key
        self._pool = pool
        self._traces = trace_repository
        self._conversations = conversation_repository
        self.question = question
        self.trace_id: int | None = None
        self.conversation_id: int | None = None
        self.reserved_amount_usd: float | None = None
        self.reserved_day: date | None = None
        self._new_conversation_id: int | None = None
        self._has_permit = False
        self._has_slot = False
        self._started = False
        self._finalized = False
        self._closed = False

    # -- admission ------------------------------------------------------------

    async def acquire(self) -> bool:
        """Chiếm permit toàn cục rồi slot principal; `False` thì permit đã chiếm phải trả lại."""
        if self._semaphore.locked():
            return False
        await self._semaphore.acquire()
        self._has_permit = True
        if not self._principal_limits.acquire(self._principal_key):
            # Hết slot principal: tự trả permit ngay, không để caller phải nhớ `abort()`.
            self._release_admission()
            return False
        self._has_slot = True
        return True

    def _release_admission(self) -> None:
        if self._has_slot:
            self._has_slot = False
            self._principal_limits.release(self._principal_key)
        if self._has_permit:
            self._has_permit = False
            self._semaphore.release()

    # -- bàn giao từ preflight ------------------------------------------------

    def attach_conversation(self, conversation_id: int | None, *, created: bool) -> None:
        self.conversation_id = conversation_id
        if created:
            self._new_conversation_id = conversation_id

    def attach_trace(self, trace_id: int) -> None:
        self.trace_id = trace_id

    def attach_reservation(self, *, amount_usd: float, day: date) -> None:
        self.reserved_amount_usd = amount_usd
        self.reserved_day = day

    def mark_started(self) -> None:
        """Pipeline đã thật sự chạy: từ đây finalizer của graph chịu trách nhiệm chốt sổ."""
        self._started = True

    # -- chốt sổ --------------------------------------------------------------

    async def finalize_turn(self, recorder: TurnRecorder, status: str, reason: str | None) -> None:
        """Chốt sổ một lượt đã chạy pipeline (callback `on_finished` của graph, shielded)."""
        if self._finalized:
            return
        self._finalized = True
        await self._isolated("quyết toán ngân sách", lambda: self._settle(self._settle_amount(recorder)))
        await self._isolated(
            "ghi trace",
            lambda: self._write_trace(status=status, reason=reason, recorder=recorder),
        )
        if self.conversation_id is not None:
            await self._isolated(
                "lưu lượt",
                lambda: self._save_turn(recorder.events, answer_text=answer_text_of(recorder.events)),
            )

    async def finalize_budget(self, events: Sequence[TraceEvent], *, reason: str) -> None:
        """Lượt bị Budget Guard chặn trước mọi lệnh gọi model: trace `budget` + lượt refusal/done."""
        if self._finalized:
            return
        self._finalized = True
        await self._isolated(
            "ghi trace",
            lambda: self._write_trace(status="budget", reason=reason, recorder=None),
        )
        if self.conversation_id is not None:
            await self._isolated("lưu lượt", lambda: self._save_turn(events, answer_text=None))

    async def close(self) -> None:
        """Idempotent: trả permit/slot đúng một lần và chốt sổ nếu lượt chưa chạy pipeline."""
        await self._finish(reason=CLIENT_CANCELLED_REASON)

    async def abort(self, *, reason: str = CLIENT_CANCELLED_REASON) -> None:
        """Preflight lỗi trước khi trả response: cùng đường `close()` để chỉ trả slot một lần."""
        await self._finish(reason=reason)

    async def _finish(self, *, reason: str) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if not self._started and not self._finalized:
                self._finalized = True
                await self._abort_turn(reason=reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("chốt sổ lượt bị bỏ dở (trace_id=%s) thất bại", self.trace_id)
        finally:
            self._release_admission()

    async def _abort_turn(self, *, reason: str = CLIENT_CANCELLED_REASON) -> None:
        """Lượt chưa gọi model: xoá hội thoại vừa tạo, quyết toán 0, ghi trace `error`.

        `quota_exempt` chỉ được đặt cho lỗi hạ tầng (xem `_write_trace`), không đặt cho
        `client_cancelled` (ADR-0008).
        """
        if self._new_conversation_id is not None:
            await self._isolated("xoá hội thoại vừa tạo", self._delete_new_conversation)
        if self.trace_id is None:
            return
        await self._isolated("quyết toán ngân sách", lambda: self._settle(0.0))
        await self._isolated(
            "ghi trace",
            lambda: self._write_trace(status="error", reason=reason, recorder=None),
        )

    def _settle_amount(self, recorder: TurnRecorder) -> float:
        cost = recorder.total_cost()
        if recorder.cost_unknown and self.reserved_amount_usd is not None:
            # Còn lệnh gọi model chưa trả cost (huỷ/timeout/provider lỗi): không quyết toán thấp
            # hơn khoản đã giữ, vì chi phí thật có thể đã phát sinh.
            return max(cost, self.reserved_amount_usd)
        return cost

    async def _settle(self, actual_cost_usd: float) -> None:
        if self.trace_id is None or self.reserved_amount_usd is None:
            return
        await settle(self._pool, trace_id=self.trace_id, actual_cost_usd=actual_cost_usd)

    async def _write_trace(self, *, status: str, reason: str | None, recorder: TurnRecorder | None) -> None:
        if self.trace_id is None:
            return
        if recorder is None:
            detail: dict[str, Any] = {}
            intent: str | None = None
            degraded = False
            cost_usd = 0.0
            latency_ms = 0
        else:
            detail = recorder.build_detail()
            intent = recorder.intent
            degraded = recorder.degraded
            cost_usd = recorder.total_cost()
            latency_ms = recorder.total_ms if recorder.total_ms is not None else recorder.elapsed_ms()
        if reason is not None:
            detail["reason"] = reason
        if status == "error" and reason != CLIENT_CANCELLED_REASON:
            # Hạ tầng/provider/timeout không bị tính vào hạn mức; huỷ do client thì vẫn tính.
            detail["quota_exempt"] = True
        await self._traces.finalize_trace(
            self.trace_id,
            status=status,
            intent=intent,
            degraded=degraded,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            detail=detail,
        )

    async def _save_turn(self, events: Iterable[TraceEvent], *, answer_text: str | None) -> None:
        if self.trace_id is None or self.conversation_id is None:
            return
        await self._conversations.save_turn(
            self.conversation_id,
            self.trace_id,
            self.question,
            events,
            answer_text,
        )
        await self._conversations.touch(self.conversation_id)

    async def _delete_new_conversation(self) -> None:
        if self._new_conversation_id is not None:
            await self._conversations.delete(self._new_conversation_id)
            self._new_conversation_id = None

    async def _isolated(self, step: str, action: Callable[[], Awaitable[None]]) -> None:
        try:
            await action()
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("chốt sổ lượt (trace_id=%s) thất bại ở bước %s", self.trace_id, step)


class TurnStreamingResponse(StreamingResponse):
    """`StreamingResponse` đóng lease trong `finally` của `__call__`.

    Client ngắt giữa lượt làm Starlette huỷ task stream; đóng iterator ở đây để `stream_turn`
    kịp huỷ lệnh gọi model và chạy finalizer trước khi trả permit/slot.
    """

    def __init__(self, *args: Any, lease: TurnLease, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._lease = lease

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                aclose = getattr(self.body_iterator, "aclose", None)
                if aclose is not None:
                    await aclose()
            except BaseException:
                LOGGER.debug("đóng iterator SSE thất bại", exc_info=True)
            finally:
                # Chốt sổ trong task riêng: huỷ task ASGI ngoài không được cắt ngang bước
                # quyết toán/ghi trace, nhưng vẫn phải chờ chốt sổ xong mới trả permit.
                closer = asyncio.ensure_future(self._lease.close())
                try:
                    await asyncio.shield(closer)
                except asyncio.CancelledError:
                    with suppress(asyncio.CancelledError):
                        await closer
                    raise


def answer_text_of(events: Iterable[TraceEvent]) -> str | None:
    """Text của event `answer` cuối cùng; `None` khi lượt không có event `answer`."""
    answer: str | None = None
    for event, data in events:
        if event == "answer":
            text = data.get("text")
            answer = text if isinstance(text, str) else None
    return answer


__all__ = [
    "CLIENT_CANCELLED_REASON",
    "MAX_CONCURRENT_TURNS_PER_PRINCIPAL",
    "PrincipalLimits",
    "TraceEvent",
    "TurnLease",
    "TurnStreamingResponse",
    "answer_text_of",
]
