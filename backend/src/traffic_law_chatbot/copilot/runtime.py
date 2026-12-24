"""CopilotRunManager: khóa đơn vụ, SSE event_seq, dừng và phục hồi sau khởi động lại.

Mọi trạng thái nằm trong PostgreSQL; luồng chạy là `asyncio.Task` độc lập với kết nối HTTP.
Không có cuộc gọi mạng ngoài nào trong module này (kể cả lúc đối soát khởi động).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal, Protocol, cast, runtime_checkable
from zoneinfo import ZoneInfo

from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.copilot.engine_policy import (
    ENGINE_MODES,
    EngineMode,
    EnginePolicy,
    EnginePolicyConfig,
    engine_allowed,
    evaluate_engine_policy,
)
from traffic_law_chatbot.db import copilot_budget, copilot_cases, copilot_runs
from traffic_law_chatbot.security.clock import Clock

LOGGER = logging.getLogger(__name__)

_MONEY_QUANTUM = Decimal("0.000001")
_SSE_KEEPALIVE_SECONDS = 15.0
_FORBIDDEN_STATE_KEYS = frozenset({"excerpt_text", "redacted_text"})

EVENT_TYPES = frozenset(
    {
        "step_started",
        "tool_called",
        "step_completed",
        "budget_update",
        "draft_ready",
        "paused",
        "error",
        "done",
    }
)
TERMINAL_STATUSES = frozenset({"draft_ready", "unverified", "stopped", "paused_restart", "paused_budget", "error"})
RESULT_STATUSES = frozenset({"draft_ready", "unverified", "stopped", "paused_budget", "error"})


class CopilotRuntimeError(Exception):
    """Lỗi nghiệp vụ của runtime; router ánh xạ sang HTTP status tương ứng."""


class RunNotFoundError(CopilotRuntimeError):
    pass


class CaseNotFoundError(CopilotRuntimeError):
    pass


class EngineNotAllowedError(CopilotRuntimeError):
    def __init__(self, policy: EnginePolicy, engine_mode: str) -> None:
        self.policy = policy
        self.engine_mode = engine_mode
        super().__init__(_engine_blocked_detail(policy, engine_mode))


class ActiveRunConflictError(CopilotRuntimeError):
    pass


class RunNotResumableError(CopilotRuntimeError):
    pass


class BudgetExhaustedError(CopilotRuntimeError):
    pass


class EngineUnavailableError(CopilotRuntimeError):
    pass


def _engine_blocked_detail(policy: EnginePolicy, engine_mode: str) -> str:
    if policy.status == "pending":
        return (
            "Chưa được phép chạy điều tra AI: báo cáo nghiệm thu 30 ca chưa đủ điều kiện "
            "hoặc chưa được chỉ định."
        )
    if policy.status == "manual_only":
        return "Chưa được phép chạy điều tra AI: cả hai nhánh đều chưa đạt nghiệm thu; chỉ xử lý thủ công."
    return f"Chưa được phép chạy nhánh {engine_mode or 'đã chọn'}: nhánh này chưa đạt nghiệm thu 30 ca."


def _money(value: Decimal | float | int | str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"số tiền không hợp lệ: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"số tiền không hữu hạn: {value!r}")
    if amount < 0:
        amount = Decimal(0)
    return amount.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    return str(value)


def _sanitize_state(state: Any) -> dict[str, Any]:
    """Giữ checkpoint dạng JSON object và loại mọi bản sao text trích đoạn."""
    if not isinstance(state, Mapping):
        return {}

    def clean(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {str(key): clean(item) for key, item in value.items() if str(key) not in _FORBIDDEN_STATE_KEYS}
        if isinstance(value, (list, tuple)):
            return [clean(item) for item in value]
        return _jsonable(value)

    result = clean(state)
    return result if isinstance(result, dict) else {}


@dataclass(frozen=True, slots=True)
class RunRecord:
    id: int
    case_id: int
    engine_mode: str
    status: str
    step_count: int
    tool_call_count: int
    cost_usd: Decimal
    cost_unknown: bool
    last_call_uncertain: bool
    state: dict[str, Any]
    draft: Any | None
    cancel_requested_at: datetime | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "case_id": self.case_id,
            "engine_mode": self.engine_mode,
            "status": self.status,
            "step_count": self.step_count,
            "tool_call_count": self.tool_call_count,
            "cost_usd": float(self.cost_usd),
            "cost_unknown": self.cost_unknown,
            "last_call_uncertain": self.last_call_uncertain,
            "cancel_requested_at": self.cancel_requested_at.isoformat() if self.cancel_requested_at else None,
            "state": self.state,
            "draft": self.draft,
        }


@dataclass(frozen=True, slots=True)
class RunEvent:
    run_id: int
    event_seq: int
    event_type: str
    payload: dict[str, Any]
    created_at: datetime | None = None

    def as_sse_frame(self) -> str:
        data = _jsonable(self.payload)
        return (
            f"id: {self.event_seq}\n"
            f"event: {self.event_type}\n"
            f"data: {_json_dumps(data)}\n\n"
        )


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _record_from_db(run: copilot_runs.CopilotRun) -> RunRecord:
    state = dict(run.state_json) if isinstance(run.state_json, Mapping) else {}
    return RunRecord(
        id=int(run.id),
        case_id=int(run.case_id),
        engine_mode=str(run.engine_mode),
        status=str(run.status),
        step_count=int(run.step_count or 0),
        tool_call_count=int(run.tool_call_count or 0),
        cost_usd=_money(run.cost_usd or 0),
        cost_unknown=bool(run.cost_unknown),
        last_call_uncertain=bool(run.last_call_uncertain),
        state=state,
        draft=run.draft_json,
        cancel_requested_at=run.cancel_requested_at,
    )


def _event_from_db(event: copilot_runs.RunEvent) -> RunEvent:
    payload = dict(event.payload_json) if isinstance(event.payload_json, Mapping) else {}
    return RunEvent(
        run_id=int(event.run_id),
        event_seq=int(event.event_seq),
        event_type=str(event.event_type),
        payload=payload,
        created_at=event.created_at,
    )


@dataclass(frozen=True, slots=True)
class CopilotRunContext:
    run_id: int
    case_id: int
    engine_mode: EngineMode
    state: dict[str, Any]
    cancel_event: asyncio.Event
    emitter: CopilotRunEmitter


@dataclass(frozen=True, slots=True)
class CopilotEngineResult:
    status: Literal["draft_ready", "unverified", "stopped", "paused_budget", "error"]
    state: Mapping[str, Any] = field(default_factory=dict)
    draft: Mapping[str, Any] | None = None
    cost_usd: Decimal | float = 0
    cost_unknown: bool = False
    step_count: int = 0
    tool_call_count: int = 0
    error_message: str | None = None


@runtime_checkable
class CopilotRunEmitter(Protocol):
    async def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> int: ...

    async def record_step(
        self,
        *,
        step_seq: int,
        node_name: str,
        tool_name: str | None = None,
        status: str = "completed",
        latency_ms: int = 0,
        cost_usd: Decimal | float = 0,
        summary: Mapping[str, Any] | None = None,
    ) -> None: ...

    async def save_state(self, state: Mapping[str, Any]) -> None: ...

    async def record_cost(self, cost_usd: Decimal | float, *, cost_unknown: bool = False) -> None: ...

    def is_cancelled(self) -> bool: ...


@runtime_checkable
class CopilotEngineRunner(Protocol):
    async def run(self, context: CopilotRunContext) -> CopilotEngineResult: ...


class CopilotSubscription:
    def __init__(self, manager: CopilotRunManager, run_id: int) -> None:
        self._manager = manager
        self.run_id = run_id
        self.queue: asyncio.Queue[RunEvent | None] = asyncio.Queue()

    async def close(self) -> None:
        self._manager._unsubscribe(self)


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    month: str
    limit: Decimal
    warning: Decimal
    spent: Decimal
    reserved: Decimal
    remaining: Decimal
    warning_active: bool
    engine_policy: EnginePolicy

    def as_dict(self) -> dict[str, Any]:
        return {
            "month": self.month,
            "limit": float(self.limit),
            "warning": float(self.warning),
            "spent": float(self.spent),
            "reserved": float(self.reserved),
            "remaining": float(self.remaining),
            "warning_active": self.warning_active,
            "engine_policy": self.engine_policy.as_api_dict(),
        }


class _RunEmitter:
    def __init__(self, manager: CopilotRunManager, run_id: int, cancel_event: asyncio.Event) -> None:
        self._manager = manager
        self._run_id = run_id
        self._cancel_event = cancel_event

    async def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> int:
        return await self._manager._append_event(self._run_id, event_type, payload or {})

    async def record_step(
        self,
        *,
        step_seq: int,
        node_name: str,
        tool_name: str | None = None,
        status: str = "completed",
        latency_ms: int = 0,
        cost_usd: Decimal | float = 0,
        summary: Mapping[str, Any] | None = None,
    ) -> None:
        await self._manager._record_step(
            self._run_id,
            step_seq=step_seq,
            node_name=node_name,
            tool_name=tool_name,
            status=status,
            latency_ms=latency_ms,
            cost_usd=cost_usd,
            summary=summary or {},
        )

    async def save_state(self, state: Mapping[str, Any]) -> None:
        await self._manager._save_state(self._run_id, state)

    async def record_cost(self, cost_usd: Decimal | float, *, cost_unknown: bool = False) -> None:
        await self._manager._record_cost(self._run_id, cost_usd, cost_unknown=cost_unknown)

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()


class CopilotRunManager:
    """Quản lý vòng đời run điều tra trong 1 process uvicorn."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        clock: Clock,
        runners: Mapping[str, CopilotEngineRunner] | None = None,
        engine_policy_config: EnginePolicyConfig | None = None,
        budget_limit_usd: Decimal | float = Decimal("2.00"),
        warning_ratio: Decimal | float = Decimal("0.80"),
        timezone_name: str = "Asia/Ho_Chi_Minh",
    ) -> None:
        self._pool = pool
        self._clock = clock
        self._runners: dict[str, CopilotEngineRunner] = dict(runners or {})
        self._engine_policy_config = engine_policy_config or EnginePolicyConfig()
        self._budget_limit = _money(budget_limit_usd)
        ratio = Decimal(str(warning_ratio))
        self._warning = _money(self._budget_limit * ratio)
        self._timezone_name = timezone_name
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._cancel_events: dict[int, asyncio.Event] = {}
        self._subscribers: dict[int, set[asyncio.Queue[RunEvent | None]]] = {}

    def set_runners(self, runners: Mapping[str, CopilotEngineRunner]) -> None:
        """Thay bộ runner khả dụng; app gọi lúc lifespan sau khi dựng xong HTTP client."""
        self._runners = dict(runners)

    # ------------------------------------------------------------------ policy / budget

    def evaluate_engine_policy(self) -> EnginePolicy:
        return evaluate_engine_policy(self._engine_policy_config)

    def _current_month(self) -> str:
        now = self._clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return now.astimezone(ZoneInfo(self._timezone_name)).strftime("%Y-%m")

    async def _month_totals(self, month: str) -> tuple[Decimal, Decimal]:
        budget = await copilot_budget.get_month_budget(self._pool, month)
        return _money(budget.spent_usd), _money(budget.reserved_usd)

    async def _check_budget(self) -> None:
        month = self._current_month()
        spent, reserved = await self._month_totals(month)
        if spent + reserved >= self._budget_limit:
            raise BudgetExhaustedError("Đã chạm trần ngân sách Copilot trong tháng")

    async def get_budget(self) -> BudgetSnapshot:
        month = self._current_month()
        spent, reserved = await self._month_totals(month)
        remaining = max(self._budget_limit - spent - reserved, Decimal(0))
        return BudgetSnapshot(
            month=month,
            limit=self._budget_limit,
            warning=self._warning,
            spent=spent,
            reserved=reserved,
            remaining=remaining,
            warning_active=(spent + reserved) >= self._warning,
            engine_policy=self.evaluate_engine_policy(),
        )

    # ------------------------------------------------------------------ run lifecycle

    async def get_run(self, run_id: int) -> RunRecord | None:
        run = await copilot_runs.get_run(self._pool, run_id)
        return _record_from_db(run) if run is not None else None

    async def start_run(self, *, case_id: int, engine_mode: str | None) -> RunRecord:
        policy = self.evaluate_engine_policy()
        chosen = engine_mode if engine_mode is not None else policy.default_engine
        if chosen is None or chosen not in ENGINE_MODES or not engine_allowed(policy, chosen):
            raise EngineNotAllowedError(policy, engine_mode or "")
        if chosen not in self._runners:
            raise EngineUnavailableError(f"Engine {chosen} chưa được cấu hình")
        if await copilot_cases.get_case(self._pool, case_id) is None:
            raise CaseNotFoundError("Không tìm thấy hồ sơ")
        await self._check_budget()

        try:
            run_id = await copilot_runs.create_run(self._pool, case_id=case_id, engine_mode=chosen)
        except copilot_runs.ActiveRunExists as exc:
            raise ActiveRunConflictError("Đã có một vụ điều tra đang chạy") from exc
        run = await self.get_run(run_id)
        if run is None:
            raise RuntimeError("không tạo được run")
        self._spawn_task(run.id)
        return run

    async def stop_run(self, run_id: int) -> RunRecord:
        current = await self.get_run(run_id)
        if current is None:
            raise RunNotFoundError("Không tìm thấy run")
        if current.status != "running":
            return current
        stopped = await copilot_runs.request_cancel(self._pool, run_id)
        if stopped is None:
            raise RunNotFoundError("Không tìm thấy run")
        event = self._cancel_events.get(run_id)
        if event is not None:
            event.set()
        return _record_from_db(stopped)

    async def resume_run(self, run_id: int) -> RunRecord:
        current = await self.get_run(run_id)
        if current is None:
            raise RunNotFoundError("Không tìm thấy run")
        policy = self.evaluate_engine_policy()
        if not engine_allowed(policy, current.engine_mode):
            raise EngineNotAllowedError(policy, current.engine_mode)
        if current.status != "paused_restart":
            raise RunNotResumableError("Chỉ có thể tiếp tục run đang tạm dừng sau khởi động lại")
        if current.engine_mode not in self._runners:
            raise EngineUnavailableError(f"Engine {current.engine_mode} chưa được cấu hình")
        await self._check_budget()

        try:
            updated = await copilot_runs.update_run(self._pool, run_id, status="running")
        except copilot_runs.ActiveRunExists as exc:
            raise ActiveRunConflictError("Đã có một vụ điều tra đang chạy") from exc
        if updated is None:
            raise RunNotFoundError("Không tìm thấy run")
        if updated.cancel_requested_at is not None:
            # Ticket 01 `update_run` không mở trường xoá cờ dừng; mở lại phải xoá cờ cũ.
            async with self._pool.connection() as conn:
                await conn.execute("UPDATE copilot_runs SET cancel_requested_at = NULL WHERE id = %s", (run_id,))
        run = await self.get_run(run_id)
        if run is None:
            raise RunNotFoundError("Không tìm thấy run")
        self._spawn_task(run.id)
        return run

    def _spawn_task(self, run_id: int) -> None:
        old = self._tasks.get(run_id)
        if old is not None and not old.done():
            old.cancel()
        self._cancel_events[run_id] = asyncio.Event()
        task = asyncio.create_task(self._run_engine(run_id), name=f"copilot-run-{run_id}")
        self._tasks[run_id] = task

        def _cleanup(done: asyncio.Task[None]) -> None:
            if self._tasks.get(run_id) is done:
                self._tasks.pop(run_id, None)
                self._cancel_events.pop(run_id, None)

        task.add_done_callback(_cleanup)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._cancel_events.clear()
        for queues in list(self._subscribers.values()):
            for queue in list(queues):
                queue.put_nowait(None)
        self._subscribers.clear()

    # ------------------------------------------------------------------ execution

    async def _run_engine(self, run_id: int) -> None:
        try:
            run = await self.get_run(run_id)
            if run is None or run.status != "running":
                return
            runner = self._runners.get(run.engine_mode)
            if runner is None:
                await self._finalize_run(
                    run_id,
                    result_status="error",
                    state=None,
                    draft=None,
                    cost_usd=0,
                    cost_unknown=False,
                    step_count=0,
                    tool_call_count=0,
                    cancel_event=self._cancel_events.get(run_id),
                    error_message="Engine điều tra chưa được cấu hình",
                )
                return
            cancel_event = self._cancel_events.get(run_id)
            if cancel_event is None:
                cancel_event = asyncio.Event()
                self._cancel_events[run_id] = cancel_event
            if run.cancel_requested_at is not None:
                cancel_event.set()
            state = await self._prepare_state(run.case_id, run.state)
            emitter = _RunEmitter(self, run_id, cancel_event)
            context = CopilotRunContext(
                run_id=run.id,
                case_id=run.case_id,
                engine_mode=cast(EngineMode, run.engine_mode),
                state=state,
                cancel_event=cancel_event,
                emitter=emitter,
            )
            try:
                result = await runner.run(context)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("engine Copilot lỗi ở run %s", run_id)
                await self._finalize_run(
                    run_id,
                    result_status="error",
                    state=None,
                    draft=None,
                    cost_usd=0,
                    cost_unknown=False,
                    step_count=0,
                    tool_call_count=0,
                    cancel_event=cancel_event,
                    error_message="Điều tra gặp lỗi nội bộ",
                )
                return
            if result is None:
                result_status = "error"
                result_state = None
                result_draft = None
                result_cost = 0
                result_unknown = False
                result_steps = 0
                result_tools = 0
                result_error = "Engine điều tra không trả kết quả"
            else:
                result_status = result.status if result.status in RESULT_STATUSES else "error"
                result_state = result.state if result.state else None
                result_draft = result.draft
                result_cost = result.cost_usd
                result_unknown = result.cost_unknown
                result_steps = int(result.step_count or 0)
                result_tools = int(result.tool_call_count or 0)
                result_error = result.error_message
            await self._finalize_run(
                run_id,
                result_status=result_status,
                state=result_state,
                draft=result_draft,
                cost_usd=result_cost,
                cost_unknown=result_unknown,
                step_count=result_steps,
                tool_call_count=result_tools,
                cancel_event=cancel_event,
                error_message=result_error,
            )
        except asyncio.CancelledError:
            # Shutdown: giữ nguyên status 'running' để lần khởi động sau đối soát paused_restart.
            raise
        except Exception:
            LOGGER.exception("xử lý run Copilot %s thất bại", run_id)

    async def _prepare_state(self, case_id: int, state: Mapping[str, Any]) -> dict[str, Any]:
        prepared = _sanitize_state(state)
        active_ids = {int(excerpt.id) for excerpt in await copilot_cases.list_excerpts(self._pool, case_id=case_id)}
        raw_single = prepared.get("excerpt_id")
        if isinstance(raw_single, int) and not isinstance(raw_single, bool) and raw_single not in active_ids:
            prepared.pop("excerpt_id", None)
        for key in ("excerpt_ids", "approved_excerpt_ids"):
            raw_ids = prepared.get(key)
            if not isinstance(raw_ids, list):
                continue
            ids = sorted(
                {
                    int(item)
                    for item in raw_ids
                    if isinstance(item, int) and not isinstance(item, bool) and item in active_ids
                }
            )
            prepared[key] = ids
        return prepared

    async def _save_state(self, run_id: int, state: Mapping[str, Any]) -> None:
        sanitized = _sanitize_state(state)
        await copilot_runs.update_run(self._pool, run_id, state_json=sanitized)

    async def _record_cost(self, run_id: int, cost_usd: Decimal | float, *, cost_unknown: bool) -> None:
        current = await copilot_runs.get_run(self._pool, run_id)
        if current is None:
            return
        existing_cost = _money(current.cost_usd or 0)
        amount = _money(cost_usd)
        final_cost = max(existing_cost, amount)
        final_unknown = bool(current.cost_unknown) or bool(cost_unknown)
        if final_cost == existing_cost and final_unknown == bool(current.cost_unknown):
            return
        await copilot_runs.update_run(self._pool, run_id, cost_usd=final_cost, cost_unknown=final_unknown)

    async def _record_step(
        self,
        run_id: int,
        *,
        step_seq: int,
        node_name: str,
        tool_name: str | None,
        status: str,
        latency_ms: int,
        cost_usd: Decimal | float,
        summary: Mapping[str, Any],
    ) -> None:
        step_seq = int(step_seq)
        if step_seq < 1:
            raise ValueError("step_seq phải >= 1")
        cost = _money(cost_usd)
        latency = max(0, int(latency_ms))
        payload = _jsonable(dict(summary))
        try:
            await copilot_runs.record_step(
                self._pool,
                run_id,
                step_seq=step_seq,
                node_name=node_name,
                tool_name=tool_name,
                status=status,
                latency_ms=latency,
                cost_usd=cost,
                summary_json=payload if isinstance(payload, dict) else {},
            )
        except UniqueViolation as exc:
            if exc.diag.constraint_name != "copilot_run_steps_run_step_seq_key":
                raise
        steps = await copilot_runs.list_steps(self._pool, run_id)
        current = await copilot_runs.get_run(self._pool, run_id)
        if current is None:
            return
        max_step = max((step.step_seq for step in steps), default=0)
        tool_count = sum(1 for step in steps if step.tool_name is not None)
        await copilot_runs.update_run(
            self._pool,
            run_id,
            step_count=max(int(current.step_count or 0), step_seq, max_step),
            tool_call_count=max(int(current.tool_call_count or 0), tool_count),
        )

    async def _append_event(
        self,
        run_id: int,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
    ) -> int:
        if event_type not in EVENT_TYPES:
            raise ValueError(f"event_type không hợp lệ: {event_type!r}")
        body = _jsonable(dict(payload or {}))
        try:
            db_event = await copilot_runs.append_event(
                self._pool,
                run_id,
                event_type,
                body if isinstance(body, dict) else {},
            )
        except copilot_runs.RunNotFound as exc:
            raise RunNotFoundError("Không tìm thấy run") from exc
        event = _event_from_db(db_event)
        self._fanout(event)
        return event.event_seq

    def _fanout(self, event: RunEvent) -> None:
        queues = self._subscribers.get(event.run_id)
        if not queues:
            return
        for queue in list(queues):
            queue.put_nowait(event)

    async def _finalize_run(
        self,
        run_id: int,
        *,
        result_status: str,
        state: Mapping[str, Any] | None,
        draft: Any | None,
        cost_usd: Decimal | float,
        cost_unknown: bool,
        step_count: int,
        tool_call_count: int,
        cancel_event: asyncio.Event | None,
        error_message: str | None = None,
    ) -> None:
        current = await copilot_runs.get_run(self._pool, run_id)
        if current is None:
            return
        cancel_requested = bool(current.cancel_requested_at) or (
            cancel_event is not None and cancel_event.is_set()
        )
        final_status = "stopped" if cancel_requested else result_status
        steps = await copilot_runs.list_steps(self._pool, run_id)
        max_step = max((step.step_seq for step in steps), default=0)
        step_tool_count = sum(1 for step in steps if step.tool_name is not None)
        final_step_count = max(int(current.step_count or 0), int(step_count), max_step)
        final_tool_count = max(int(current.tool_call_count or 0), int(tool_call_count), step_tool_count)
        existing_cost = _money(current.cost_usd or 0)
        final_cost = max(existing_cost, _money(cost_usd))
        final_cost_unknown = bool(current.cost_unknown) or bool(cost_unknown)
        sanitized_state = _sanitize_state(state) if state is not None else None
        sanitized_draft = _jsonable(draft) if draft is not None else None
        await copilot_runs.update_run(
            self._pool,
            run_id,
            status=final_status,
            step_count=final_step_count,
            tool_call_count=final_tool_count,
            cost_usd=final_cost,
            cost_unknown=final_cost_unknown,
            state_json=sanitized_state,
            draft_json=sanitized_draft,
        )
        existing_types = {event.event_type for event in await copilot_runs.list_events_after(self._pool, run_id)}
        if final_status == "draft_ready" and "draft_ready" not in existing_types:
            await self._append_event(
                run_id,
                "draft_ready",
                {"status": "draft_ready", "has_draft": sanitized_draft is not None},
            )
        if final_status == "paused_budget" and "paused" not in existing_types:
            await self._append_event(
                run_id,
                "paused",
                {"status": "paused_budget", "reason": "budget"},
            )
        if final_status == "paused_restart" and "paused" not in existing_types:
            await self._append_event(
                run_id,
                "paused",
                {
                    "status": "paused_restart",
                    "reason": "paused_restart",
                    "last_call_uncertain": bool(current.last_call_uncertain),
                },
            )
        if final_status == "error" and "error" not in existing_types:
            await self._append_event(
                run_id,
                "error",
                {
                    "status": "error",
                    "code": "engine_error",
                    "message": error_message or "Điều tra gặp lỗi nội bộ",
                },
            )
        await self._append_event(
            run_id,
            "done",
            {
                "status": final_status,
                "step_count": final_step_count,
                "tool_call_count": final_tool_count,
                "cost_usd": float(final_cost),
                "cost_unknown": final_cost_unknown,
            },
        )

    # ------------------------------------------------------------------ startup reconciliation

    async def reconcile_startup(self) -> int:
        """Đối soát sau khởi động lại bằng repository Ticket 01; không gọi lại dịch vụ ngoài."""
        summary = await copilot_runs.reconcile_restart(self._pool)
        for run_id in summary.paused_run_ids:
            run = await copilot_runs.get_run(self._pool, run_id)
            if run is None:
                continue
            steps = await copilot_runs.list_steps(self._pool, run_id)
            last_step_seq = max((step.step_seq for step in steps), default=0)
            await self._append_event(
                run_id,
                "paused",
                {
                    "status": "paused_restart",
                    "reason": "paused_restart",
                    "last_call_uncertain": bool(run.last_call_uncertain),
                    "last_step_seq": last_step_seq,
                },
            )
            await self._append_event(
                run_id,
                "done",
                {
                    "status": "paused_restart",
                    "step_count": int(run.step_count or 0),
                    "tool_call_count": int(run.tool_call_count or 0),
                    "cost_usd": float(_money(run.cost_usd or 0)),
                    "cost_unknown": bool(run.cost_unknown),
                },
            )
        return len(summary.paused_run_ids)

    # ------------------------------------------------------------------ SSE subscriptions / replay

    def subscribe(self, run_id: int) -> CopilotSubscription:
        subscription = CopilotSubscription(self, run_id)
        self._subscribers.setdefault(run_id, set()).add(subscription.queue)
        return subscription

    def _unsubscribe(self, subscription: CopilotSubscription) -> None:
        queues = self._subscribers.get(subscription.run_id)
        if not queues:
            return
        queues.discard(subscription.queue)
        if not queues:
            self._subscribers.pop(subscription.run_id, None)

    async def fetch_events_after(self, run_id: int, after_seq: int) -> list[RunEvent]:
        db_events = await copilot_runs.list_events_after(self._pool, run_id, after_seq=after_seq)
        return [_event_from_db(event) for event in db_events]

    async def stream_frames(
        self,
        run_id: int,
        *,
        after_seq: int = 0,
        keepalive_seconds: float = _SSE_KEEPALIVE_SECONDS,
    ) -> AsyncIterator[str]:
        run = await self.get_run(run_id)
        if run is None:
            raise RunNotFoundError("Không tìm thấy run")
        subscription = self.subscribe(run_id)
        try:
            events = await self.fetch_events_after(run_id, 0)
            max_seq = events[-1].event_seq if events else 0
            snapshot_payload = {"run": run.as_dict(), "last_event_id": max_seq}
            yield f"event: snapshot\ndata: {_json_dumps(snapshot_payload)}\n\n"
            last_sent = after_seq
            last_event_type: str | None = None
            for event in events:
                if event.event_seq <= last_sent:
                    continue
                yield event.as_sse_frame()
                last_sent = event.event_seq
                last_event_type = event.event_type
            if last_event_type == "done":
                return
            if run.status in TERMINAL_STATUSES and run_id not in self._tasks:
                return
            while True:
                try:
                    event = await asyncio.wait_for(subscription.queue.get(), timeout=keepalive_seconds)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event is None:
                    return
                if event.event_seq <= last_sent:
                    continue
                yield event.as_sse_frame()
                last_sent = event.event_seq
                if event.event_type == "done":
                    return
        finally:
            await subscription.close()
