"""Kho vụ điều tra Copilot: khoá đơn vụ, bước, sự kiện SSE và đối soát sau khởi động lại (ADR-0015).

`copilot_runs` có partial unique index `uq_copilot_runs_single_active` nên tối đa một vụ
`running` tồn tại ở tầng DB; repository đổi lỗi đó thành `ActiveRunExists` để tầng API trả 409.
Sự kiện SSE dùng `event_seq` riêng, tăng đơn điệu và độc lập với `step_seq` của bước.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.copilot_budget import money as _money
from traffic_law_chatbot.db.copilot_budget import settle_web_orphans

SINGLE_ACTIVE_INDEX = "uq_copilot_runs_single_active"
ENGINE_MODES = ("workflow", "agent")
RUN_STATUSES = (
    "running",
    "draft_ready",
    "unverified",
    "stopped",
    "paused_restart",
    "paused_budget",
    "error",
)


_RUN_COLUMNS = (
    "id, case_id, engine_mode, status, step_count, tool_call_count, cost_usd, cost_unknown, "
    "last_call_uncertain, state_json, draft_json, cancel_requested_at"
)
_STEP_COLUMNS = "id, run_id, step_seq, node_name, tool_name, status, latency_ms, cost_usd, summary_json"
_EVENT_COLUMNS = "id, run_id, event_seq, event_type, payload_json, created_at"


class ClosedCase(Exception):
    pass


class ActiveRunExists(Exception):
    """Đã có vụ `running` khác; tầng API đổi thành 409 Conflict."""


class RunNotFound(Exception):
    """Mã vụ điều tra không tồn tại."""


@dataclass(frozen=True, slots=True)
class CopilotRun:
    id: int
    case_id: int
    engine_mode: str
    status: str
    step_count: int
    tool_call_count: int
    cost_usd: Decimal
    cost_unknown: bool
    last_call_uncertain: bool
    state_json: dict[str, Any] | None
    draft_json: dict[str, Any] | None
    cancel_requested_at: datetime | None


@dataclass(frozen=True, slots=True)
class RunStep:
    id: int
    run_id: int
    step_seq: int
    node_name: str | None
    tool_name: str | None
    status: str
    latency_ms: int
    cost_usd: Decimal
    summary_json: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class RunEvent:
    id: int
    run_id: int
    event_seq: int
    event_type: str
    payload_json: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RestartReconciliation:
    paused_run_ids: tuple[int, ...]
    uncertain_run_ids: tuple[int, ...]
    settled_reservation_ids: tuple[int, ...]


def _validate_status(status: str) -> str:
    if status not in RUN_STATUSES:
        raise ValueError(f"trạng thái vụ không hợp lệ: {status!r}")
    return status


async def create_run(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    engine_mode: str,
    state_json: dict[str, Any] | None = None,
) -> int:
    """Tạo vụ `running`; vi phạm khoá đơn vụ ném `ActiveRunExists` để API trả 409."""
    if engine_mode not in ENGINE_MODES:
        raise ValueError(f"nhánh điều tra không hợp lệ: {engine_mode!r}")
    try:
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO copilot_runs (case_id, engine_mode, status, state_json)
                SELECT id, %s, 'running', %s FROM copilot_cases
                WHERE id = %s AND closed_at IS NULL FOR UPDATE
                RETURNING id
                """,
                (engine_mode, Jsonb(state_json or {}), case_id),
            )
            row = await cur.fetchone()
    except UniqueViolation as exc:
        if exc.diag.constraint_name == SINGLE_ACTIVE_INDEX:
            raise ActiveRunExists("Đã có một vụ điều tra đang chạy") from exc
        raise
    if row is None:
        raise ClosedCase("Hồ sơ đã đóng hoặc không tồn tại")
    return int(row[0])


async def save_tool_usage(pool: AsyncConnectionPool, run_id: int, usage: dict[str, int]) -> None:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            """UPDATE copilot_runs SET state_json = COALESCE(state_json, '{}'::jsonb) || %s
               WHERE id=%s AND status='running'""", (Jsonb({"tool_usage": usage}), run_id),
        )
        if not cursor.rowcount:
            raise RunNotFound("Lượt điều tra không còn chạy")


async def resume_run(pool: AsyncConnectionPool, run_id: int) -> CopilotRun | None:
    try:
        async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                UPDATE copilot_runs SET status='running', cancel_requested_at=NULL, updated_at=now()
                WHERE id=%s AND status='paused_restart' AND case_id IN (
                    SELECT id FROM copilot_cases WHERE id=copilot_runs.case_id AND closed_at IS NULL FOR UPDATE
                ) RETURNING {_RUN_COLUMNS}
                """, (run_id,),
            )
            row = await cur.fetchone()
            return CopilotRun(**row) if row else None
    except UniqueViolation as exc:
        if exc.diag.constraint_name == SINGLE_ACTIVE_INDEX:
            raise ActiveRunExists("Đã có một vụ điều tra đang chạy") from exc
        raise


async def get_run(pool: AsyncConnectionPool, run_id: int) -> CopilotRun | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"SELECT {_RUN_COLUMNS} FROM copilot_runs WHERE id = %s", (run_id,))
        row = await cur.fetchone()
    return CopilotRun(**row) if row else None


async def update_run(
    pool: AsyncConnectionPool,
    run_id: int,
    *,
    status: str | None = None,
    step_count: int | None = None,
    tool_call_count: int | None = None,
    cost_usd: Decimal | float | None = None,
    cost_unknown: bool | None = None,
    last_call_uncertain: bool | None = None,
    state_json: dict[str, Any] | None = None,
    draft_json: dict[str, Any] | None = None,
) -> CopilotRun | None:
    """Cập nhật từng phần vụ điều tra; trả `None` nếu không có vụ.

    Chuyển bất kỳ vụ nào sang `running` cũng đi qua partial unique index nên có thể ném
    `ActiveRunExists`.
    """
    assignments: list[str] = []
    params: list[Any] = []
    if status is not None:
        assignments.append("status = %s")
        params.append(_validate_status(status))
    if step_count is not None:
        if step_count < 0:
            raise ValueError("step_count không âm")
        assignments.append("step_count = %s")
        params.append(int(step_count))
    if tool_call_count is not None:
        if tool_call_count < 0:
            raise ValueError("tool_call_count không âm")
        assignments.append("tool_call_count = %s")
        params.append(int(tool_call_count))
    if cost_usd is not None:
        cost = _money(cost_usd)
        if cost < 0:
            raise ValueError("cost_usd không âm")
        assignments.append("cost_usd = %s")
        params.append(cost)
    if cost_unknown is not None:
        assignments.append("cost_unknown = %s")
        params.append(bool(cost_unknown))
    if last_call_uncertain is not None:
        assignments.append("last_call_uncertain = %s")
        params.append(bool(last_call_uncertain))
    if state_json is not None:
        assignments.append(
            "state_json = %s || CASE WHEN state_json ? 'tool_usage' THEN "
            "jsonb_build_object('tool_usage', state_json->'tool_usage') ELSE '{}'::jsonb END"
        )
        params.append(Jsonb(state_json))
    if draft_json is not None:
        assignments.append("draft_json = %s")
        params.append(Jsonb(draft_json))
    if not assignments:
        return await get_run(pool, run_id)
    assignments.append("updated_at = now()")
    params.append(run_id)
    try:
        async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"UPDATE copilot_runs SET {', '.join(assignments)} WHERE id = %s RETURNING {_RUN_COLUMNS}",
                params,
            )
            row = await cur.fetchone()
    except UniqueViolation as exc:
        if exc.diag.constraint_name == SINGLE_ACTIVE_INDEX:
            raise ActiveRunExists("Đã có một vụ điều tra đang chạy") from exc
        raise
    return CopilotRun(**row) if row else None


async def request_cancel(pool: AsyncConnectionPool, run_id: int) -> CopilotRun | None:
    """Ghi `cancel_requested_at` lần đầu; gọi lặp giữ nguyên thời điểm dừng ban đầu."""
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE copilot_runs
            SET cancel_requested_at = COALESCE(cancel_requested_at, now()), updated_at = now()
            WHERE id = %s
            RETURNING {_RUN_COLUMNS}
            """,
            (run_id,),
        )
        row = await cur.fetchone()
    return CopilotRun(**row) if row else None


async def record_step(
    pool: AsyncConnectionPool,
    run_id: int,
    *,
    step_seq: int,
    node_name: str,
    tool_name: str | None = None,
    status: str,
    latency_ms: int = 0,
    cost_usd: Decimal | float = Decimal(0),
    summary_json: dict[str, Any] | None = None,
) -> int:
    """Ghi một bước của vụ; `(run_id, step_seq)` do DB chặn trùng."""
    if step_seq < 0:
        raise ValueError("step_seq không âm")
    if latency_ms < 0:
        raise ValueError("latency_ms không âm")
    cost = _money(cost_usd)
    if cost < 0:
        raise ValueError("cost_usd không âm")
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO copilot_run_steps (
                run_id, step_seq, node_name, tool_name, status, latency_ms, cost_usd, summary_json
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (run_id, step_seq, node_name, tool_name, status, int(latency_ms), cost, Jsonb(summary_json or {})),
        )
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("không nhận được id bước điều tra")
    return int(row[0])


async def list_steps(pool: AsyncConnectionPool, run_id: int) -> list[RunStep]:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_STEP_COLUMNS} FROM copilot_run_steps WHERE run_id = %s ORDER BY step_seq, id",
            (run_id,),
        )
        rows = await cur.fetchall()
    return [RunStep(**row) for row in rows]


async def append_event(
    pool: AsyncConnectionPool,
    run_id: int,
    event_type: str,
    payload_json: dict[str, Any] | None = None,
) -> RunEvent:
    """Ghi sự kiện với `event_seq = max + 1` dưới khoá dòng vụ để thứ tự luôn đơn điệu."""
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT id FROM copilot_runs WHERE id = %s FOR UPDATE", (run_id,))
        if await cur.fetchone() is None:
            raise RunNotFound(f"không có vụ điều tra #{run_id}")
        await cur.execute(
            f"""
            INSERT INTO copilot_run_events (run_id, event_seq, event_type, payload_json)
            SELECT %s, COALESCE(MAX(event_seq), 0) + 1, %s, %s
            FROM copilot_run_events
            WHERE run_id = %s
            RETURNING {_EVENT_COLUMNS}
            """,
            (run_id, event_type, Jsonb(payload_json or {}), run_id),
        )
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("không nhận được sự kiện điều tra")
    return RunEvent(**row)


async def finalize_run(
    pool: AsyncConnectionPool,
    run_id: int,
    *,
    result_status: str,
    state_json: dict[str, Any] | None,
    draft_json: dict[str, Any] | None,
    cost_usd: Decimal | float,
    cost_unknown: bool,
    step_count: int,
    tool_call_count: int,
    cancel_requested: bool = False,
    error_message: str | None = None,
) -> tuple[CopilotRun, list[RunEvent]] | None:
    """Chốt trạng thái cuối và các sự kiện kết thúc trong cùng một transaction.

    Chỉ trả sự kiện sau khi transaction đã commit để tầng runtime phát cho subscriber;
    nếu ghi sự kiện lỗi thì trạng thái cuối cũng rollback theo, không để run dở dang.
    """
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"SELECT {_RUN_COLUMNS} FROM copilot_runs WHERE id = %s FOR UPDATE", (run_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        current = CopilotRun(**row)
        if current.status != "running":
            return None
        final_status = _validate_status(
            "stopped" if (current.cancel_requested_at is not None or cancel_requested) else result_status
        )
        await cur.execute(
            "SELECT step_seq, tool_name FROM copilot_run_steps WHERE run_id = %s",
            (run_id,),
        )
        steps = await cur.fetchall()
        max_step = max((int(step["step_seq"]) for step in steps), default=0)
        step_tool_count = sum(1 for step in steps if step["tool_name"] is not None)
        final_step_count = max(int(current.step_count or 0), int(step_count), max_step)
        final_tool_count = max(int(current.tool_call_count or 0), int(tool_call_count), step_tool_count)
        final_cost = max(_money(current.cost_usd or 0), _money(cost_usd))
        final_cost_unknown = bool(current.cost_unknown) or bool(cost_unknown)
        assignments = [
            "status = %s",
            "step_count = %s",
            "tool_call_count = %s",
            "cost_usd = %s",
            "cost_unknown = %s",
        ]
        params: list[Any] = [
            final_status,
            final_step_count,
            final_tool_count,
            final_cost,
            final_cost_unknown,
        ]
        if state_json is not None:
            assignments.append("state_json = %s")
            params.append(Jsonb(state_json))
        if draft_json is not None:
            assignments.append("draft_json = %s")
            params.append(Jsonb(draft_json))
        assignments.append("updated_at = now()")
        params.append(run_id)
        await cur.execute(
            f"UPDATE copilot_runs SET {', '.join(assignments)} WHERE id = %s RETURNING {_RUN_COLUMNS}",
            params,
        )
        updated_row = await cur.fetchone()
        if updated_row is None:
            return None
        updated = CopilotRun(**updated_row)
        await cur.execute(
            """SELECT DISTINCT event_type FROM copilot_run_events WHERE run_id = %s
               AND event_seq > (SELECT COALESCE(MAX(event_seq), 0) FROM copilot_run_events
                                WHERE run_id = %s AND event_type='done')""",
            (run_id, run_id),
        )
        existing_types = {str(event["event_type"]) for event in await cur.fetchall()}
        await cur.execute(
            "SELECT COALESCE(MAX(event_seq), 0) AS max_seq FROM copilot_run_events WHERE run_id = %s",
            (run_id,),
        )
        seq_row = await cur.fetchone()
        next_seq = int(seq_row["max_seq"]) if seq_row is not None else 0
        terminal_events: list[tuple[str, dict[str, Any]]] = []
        if final_status == "draft_ready" and "draft_ready" not in existing_types:
            terminal_events.append(
                ("draft_ready", {"status": "draft_ready", "has_draft": draft_json is not None})
            )
        if final_status == "paused_budget" and "paused" not in existing_types:
            terminal_events.append(("paused", {"status": "paused_budget", "reason": "budget"}))
        if final_status == "paused_restart" and "paused" not in existing_types:
            terminal_events.append(
                (
                    "paused",
                    {
                        "status": "paused_restart",
                        "reason": "paused_restart",
                        "last_call_uncertain": bool(current.last_call_uncertain),
                    },
                )
            )
        if final_status == "error" and "error" not in existing_types:
            terminal_events.append(
                (
                    "error",
                    {
                        "status": "error",
                        "code": "engine_error",
                        "message": error_message or "Điều tra gặp lỗi nội bộ",
                    },
                )
            )
        terminal_events.append(
            (
                "done",
                {
                    "status": final_status,
                    "step_count": final_step_count,
                    "tool_call_count": final_tool_count,
                    "cost_usd": float(final_cost),
                    "cost_unknown": final_cost_unknown,
                },
            )
        )
        events: list[RunEvent] = []
        for event_type, payload_json in terminal_events:
            next_seq += 1
            await cur.execute(
                f"""
                INSERT INTO copilot_run_events (run_id, event_seq, event_type, payload_json)
                VALUES (%s, %s, %s, %s)
                RETURNING {_EVENT_COLUMNS}
                """,
                (run_id, next_seq, event_type, Jsonb(payload_json)),
            )
            event_row = await cur.fetchone()
            if event_row is None:
                raise RuntimeError("không nhận được sự kiện điều tra")
            events.append(RunEvent(**event_row))
    return updated, events


async def list_events_after(
    pool: AsyncConnectionPool,
    run_id: int,
    *,
    after_seq: int = 0,
) -> list[RunEvent]:
    """Replay các sự kiện có `event_seq > after_seq` theo đúng thứ tự phát."""
    if after_seq < 0:
        raise ValueError("after_seq không âm")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_EVENT_COLUMNS}
            FROM copilot_run_events
            WHERE run_id = %s AND event_seq > %s
            ORDER BY event_seq
            """,
            (run_id, after_seq),
        )
        rows = await cur.fetchall()
    return [RunEvent(**row) for row in rows]


async def reconcile_restart(pool: AsyncConnectionPool) -> RestartReconciliation:
    """Đối soát lúc khởi động: không tự gọi ngoài, chỉ chuyển trạng thái và quyết toán bảo thủ.

    - Mọi vụ còn `running` chuyển `paused_restart`; `last_call_uncertain=True` nếu vụ đó có
      khoản đặt giữ đã `dispatched` (hoặc đã đánh dấu `uncertain_crash`) chưa quyết toán.
    - Mọi khoản đặt giữ chưa quyết toán (kể cả của Companion) được thu đủ 100% `amount_usd`
      vào đúng `month` đã ghim khi đặt giữ.
    """
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT id FROM copilot_runs WHERE status = 'running' ORDER BY id FOR UPDATE")
        running_ids = [int(row["id"]) for row in await cur.fetchall()]
        uncertain_ids: list[int] = []
        for run_id in running_ids:
            await cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM copilot_budget_reservations
                    WHERE run_id = %s AND actual_usd IS NULL
                      AND call_state IN ('dispatched', 'uncertain_crash')
                ) AS uncertain
                """,
                (run_id,),
            )
            row = await cur.fetchone()
            if row is not None and row["uncertain"]:
                uncertain_ids.append(run_id)
        if running_ids:
            await cur.execute(
                "UPDATE copilot_runs SET status = 'paused_restart', updated_at = now() WHERE id = ANY(%s)",
                (running_ids,),
            )
        if uncertain_ids:
            await cur.execute(
                "UPDATE copilot_runs SET last_call_uncertain = true, updated_at = now() WHERE id = ANY(%s)",
                (uncertain_ids,),
            )
        settled_ids = await settle_web_orphans(cur)
    return RestartReconciliation(
        paused_run_ids=tuple(running_ids),
        uncertain_run_ids=tuple(uncertain_ids),
        settled_reservation_ids=tuple(settled_ids),
    )
