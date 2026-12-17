"""Budget Guard: đặt giữ ngân sách ngày, quyết toán idempotent, dọn đặt giữ mồ côi (ADR-0008).

Mỗi lượt đặt giữ đúng một lần bằng `UPDATE ... WHERE spent_usd + reserved_usd + :est <= :limit`
trong cùng transaction với `INSERT budget_reservations`, nên hai lượt đồng thời không thể cùng
vượt trần. Quyết toán luôn dùng `budget_reservations.day` (lượt vắt nửa đêm vẫn trừ đúng ngày)
và chỉ thực hiện một lần nhờ cột `actual_usd`.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.security.clock import Clock

BUDGET_CLEANUP_INTERVAL_SECONDS = 60
ORPHAN_BATCH_SIZE = 100

_MONEY_QUANTUM = Decimal("0.000001")


class DuplicateBudgetReservation(Exception):
    """Trace đã có khoản đặt giữ ngân sách."""


class _InsufficientBudget(Exception):
    """Nội bộ: ném ra trong transaction để rollback sạch khi không đủ ngân sách."""


def _money(value: Decimal | float) -> Decimal:
    """Chuẩn hoá về đúng 6 chữ số của `numeric(12,6)`; float chỉ đổi sang Decimal một lần."""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"số tiền không hợp lệ: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"số tiền không hữu hạn: {value!r}")
    return amount.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def today_in_timezone(clock: Clock, tz: ZoneInfo) -> date:
    """Ngày lịch `budget_days.day` tại thời điểm `clock.now()` theo múi giờ cấu hình."""
    return clock.now().astimezone(tz).date()


def _owner_columns(*, trace_id: int | None, mcp_call_id: int | None) -> tuple[int | None, int | None]:
    if (trace_id is None) == (mcp_call_id is None):
        raise ValueError("cần đúng một chủ sở hữu: trace_id hoặc mcp_call_id")
    return trace_id, mcp_call_id


async def reserve(
    pool: AsyncConnectionPool,
    *,
    day: date,
    amount_usd: Decimal | float,
    limit_usd: Decimal | float,
    trace_id: int | None = None,
    mcp_call_id: int | None = None,
) -> bool:
    """Trả False nếu hết ngân sách; đặt giữ trùng chủ sở hữu thì ném `DuplicateBudgetReservation`."""
    trace_id, mcp_call_id = _owner_columns(trace_id=trace_id, mcp_call_id=mcp_call_id)
    amount = _money(amount_usd)
    limit = _money(limit_usd)
    if amount <= 0:
        raise ValueError("amount_usd phải lớn hơn 0")
    duplicate_constraint = (
        "budget_reservations_mcp_call_id_key" if mcp_call_id is not None else "budget_reservations_trace_id_key"
    )
    try:
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("INSERT INTO budget_days (day) VALUES (%s) ON CONFLICT (day) DO NOTHING", (day,))
            await cur.execute(
                """
                UPDATE budget_days
                SET reserved_usd = reserved_usd + %s, updated_at = now()
                WHERE day = %s AND spent_usd + reserved_usd + %s <= %s
                RETURNING day
                """,
                (amount, day, amount, limit),
            )
            if await cur.fetchone() is None:
                # Hết chỗ có thể che mất lỗi đặt giữ trùng vì INSERT chưa chạy.
                if mcp_call_id is not None:
                    await cur.execute("SELECT 1 FROM budget_reservations WHERE mcp_call_id = %s", (mcp_call_id,))
                else:
                    await cur.execute("SELECT 1 FROM budget_reservations WHERE trace_id = %s", (trace_id,))
                if await cur.fetchone() is not None:
                    owner = f"mcp_call_id={mcp_call_id}" if mcp_call_id is not None else f"trace_id={trace_id}"
                    raise DuplicateBudgetReservation(owner)
                raise _InsufficientBudget
            await cur.execute(
                "INSERT INTO budget_reservations (trace_id, mcp_call_id, day, amount_usd) VALUES (%s, %s, %s, %s)",
                (trace_id, mcp_call_id, day, amount),
            )
    except _InsufficientBudget:
        return False
    except UniqueViolation as exc:
        if exc.diag.constraint_name != duplicate_constraint:
            raise
        owner = f"mcp_call_id={mcp_call_id}" if mcp_call_id is not None else f"trace_id={trace_id}"
        raise DuplicateBudgetReservation(owner) from exc
    return True


async def settle(
    pool: AsyncConnectionPool,
    *,
    actual_cost_usd: Decimal | float,
    trace_id: int | None = None,
    mcp_call_id: int | None = None,
) -> None:
    """Quyết toán đặt giữ đúng một lần theo chủ sở hữu, kể cả khi đã bị dọn mồ côi trước đó."""
    trace_id, mcp_call_id = _owner_columns(trace_id=trace_id, mcp_call_id=mcp_call_id)
    actual = max(_money(actual_cost_usd), Decimal(0))
    owner_column = "mcp_call_id" if mcp_call_id is not None else "trace_id"
    owner_value = mcp_call_id if mcp_call_id is not None else trace_id
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT id, day, amount_usd, settled_at, actual_usd
            FROM budget_reservations
            WHERE {owner_column} = %s
            FOR UPDATE
            """,
            (owner_value,),
        )
        reservation = await cur.fetchone()
        if reservation is None or reservation["actual_usd"] is not None:
            return
        if reservation["settled_at"] is None:
            await cur.execute(
                """
                UPDATE budget_days
                SET reserved_usd = reserved_usd - %s, spent_usd = spent_usd + %s, updated_at = now()
                WHERE day = %s
                """,
                (reservation["amount_usd"], actual, reservation["day"]),
            )
        else:
            # Đã dọn mồ côi: `reserved_usd` đã được trả, chỉ cộng chi phí thật đã phát sinh.
            await cur.execute(
                "UPDATE budget_days SET spent_usd = spent_usd + %s, updated_at = now() WHERE day = %s",
                (actual, reservation["day"]),
            )
        await cur.execute(
            """
            UPDATE budget_reservations
            SET settled_at = COALESCE(settled_at, now()), actual_usd = %s
            WHERE id = %s
            """,
            (actual, reservation["id"]),
        )


async def release_orphans(
    pool: AsyncConnectionPool,
    *,
    now: datetime,
    older_than_seconds: int,
    batch_size: int = ORPHAN_BATCH_SIZE,
) -> int:
    """Dọn một lô đặt giữ chưa quyết toán quá hạn; trả số bản ghi đã dọn.

    Không ghi `actual_usd`, nên nếu finalizer tới muộn thì `settle` vẫn cộng được `spent_usd`
    mà không trừ `reserved_usd` lần hai.
    """
    cutoff = now - timedelta(seconds=older_than_seconds)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, day, amount_usd
            FROM budget_reservations
            WHERE settled_at IS NULL AND actual_usd IS NULL AND created_at < %s
            ORDER BY created_at, id
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (cutoff, batch_size),
        )
        released = await cur.fetchall()
        if not released:
            return 0
        per_day: dict[date, Decimal] = {}
        for reservation in released:
            per_day[reservation["day"]] = per_day.get(reservation["day"], Decimal(0)) + reservation["amount_usd"]
        await cur.execute(
            "UPDATE budget_reservations SET settled_at = now() WHERE id = ANY(%s)",
            ([reservation["id"] for reservation in released],),
        )
        for day, amount in per_day.items():
            await cur.execute(
                "UPDATE budget_days SET reserved_usd = reserved_usd - %s, updated_at = now() WHERE day = %s",
                (amount, day),
            )
    return len(released)
