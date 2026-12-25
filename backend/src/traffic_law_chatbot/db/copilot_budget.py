"""Sổ ngân sách tháng Copilot: đặt giữ theo từng HTTP attempt và quyết toán bảo thủ (ADR-0015 §3).

Độc lập hoàn toàn với `budget_days` của Chat. Mỗi khoản đặt giữ gắn cứng `month` tại thời điểm
tạo và mọi thao tác quyết toán dùng đúng `month` đó, kể cả khi lượt gọi vắt qua đầu tháng.
Quyết toán chỉ thực hiện một lần nhờ khoá dòng và `actual_usd`, nên retry hoặc đối soát sau
khởi động lại không trừ/cộng hai lần.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from psycopg import AsyncCursor
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.security.clock import Clock

COPILOT_OWNER_KINDS = ("run_call", "companion_call", "eval_call")
COPILOT_CALL_STATES = ("reserved", "dispatched", "completed", "uncertain_crash")

_MONEY_QUANTUM = Decimal("0.000001")
_BUDGET_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def validate_budget_month(month: str) -> str:
    if not _BUDGET_MONTH_RE.fullmatch(month):
        raise ValueError(f"kỳ ngân sách phải có dạng YYYY-MM: {month!r}")
    return month


def budget_month(clock: Clock, tz: ZoneInfo) -> str:
    """Kỳ ngân sách `YYYY-MM` tại thời điểm `clock.now()` theo múi giờ cấu hình."""
    return clock.now().astimezone(tz).strftime("%Y-%m")


def money(value: Decimal | float | int | str) -> Decimal:
    """Chuẩn hoá về `numeric(12,6)` và làm tròn LÊN: không bao giờ hạ thấp nghĩa vụ chi phí."""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"số tiền không hợp lệ: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"số tiền không hữu hạn: {value!r}")
    return amount.quantize(_MONEY_QUANTUM, rounding=ROUND_CEILING)


@dataclass(frozen=True, slots=True)
class MonthlyBudget:
    month: str
    spent_usd: Decimal
    reserved_usd: Decimal
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    id: int
    month: str
    owner_kind: str
    run_id: int | None
    step_seq: int | None
    attempt: int | None
    companion_turn_id: str | None
    eval_call_key: str | None
    call_state: str
    amount_usd: Decimal
    actual_usd: Decimal | None
    settled_at: datetime | None
    created_at: datetime


def _check_owner(
    *,
    owner_kind: str,
    run_id: int | None,
    companion_turn_id: str | None,
    eval_call_key: str | None,
) -> None:
    if owner_kind not in COPILOT_OWNER_KINDS:
        raise ValueError(f"owner_kind không hợp lệ: {owner_kind!r}")
    if owner_kind == "run_call":
        if run_id is None or companion_turn_id is not None or eval_call_key is not None:
            raise ValueError("run_call chỉ nhận run_id")
    elif owner_kind == "companion_call":
        if (
            run_id is not None
            or not companion_turn_id
            or not companion_turn_id.strip()
            or eval_call_key is not None
        ):
            raise ValueError("companion_call chỉ nhận companion_turn_id không rỗng")
    elif run_id is not None or companion_turn_id is not None or not eval_call_key or not eval_call_key.strip():
        raise ValueError("eval_call chỉ nhận eval_call_key không rỗng")


async def reserve_call(
    pool: AsyncConnectionPool,
    *,
    month: str,
    owner_kind: str,
    amount_usd: Decimal | float,
    limit_usd: Decimal | float,
    run_id: int | None = None,
    step_seq: int | None = None,
    attempt: int | None = None,
    companion_turn_id: str | None = None,
    eval_call_key: str | None = None,
) -> int | None:
    """Đặt giữ nguyên tử cho một HTTP attempt; trả id khoản giữ hoặc `None` nếu chạm trần.

    `UPDATE ... WHERE spent_usd + reserved_usd + amount <= limit` khoá dòng tháng nên hai
    attempt đồng thời không thể cùng lọt qua khe trần ngân sách.
    """
    validate_budget_month(month)
    _check_owner(
        owner_kind=owner_kind,
        run_id=run_id,
        companion_turn_id=companion_turn_id,
        eval_call_key=eval_call_key,
    )
    amount = money(amount_usd)
    limit = money(limit_usd)
    if amount <= 0:
        raise ValueError("amount_usd phải lớn hơn 0")
    resolved_attempt = 1 if attempt is None else attempt
    if resolved_attempt < 1:
        raise ValueError("attempt phải >= 1")
    if step_seq is not None and step_seq < 0:
        raise ValueError("step_seq không âm")
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO copilot_budget_months (month, spent_usd, reserved_usd)
            VALUES (%s, 0, 0)
            ON CONFLICT (month) DO NOTHING
            """,
            (month,),
        )
        await cur.execute(
            """
            UPDATE copilot_budget_months
            SET reserved_usd = reserved_usd + %s, updated_at = now()
            WHERE month = %s AND spent_usd + reserved_usd + %s <= %s
            RETURNING month
            """,
            (amount, month, amount, limit),
        )
        if await cur.fetchone() is None:
            return None
        await cur.execute(
            """
            INSERT INTO copilot_budget_reservations (
                month, owner_kind, run_id, step_seq, attempt, companion_turn_id, eval_call_key,
                call_state, amount_usd
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'reserved', %s)
            RETURNING id
            """,
            (
                month,
                owner_kind,
                run_id,
                step_seq,
                resolved_attempt,
                companion_turn_id,
                eval_call_key,
                amount,
            ),
        )
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("không nhận được id khoản đặt giữ Copilot")
    return int(row[0])


async def mark_dispatched(pool: AsyncConnectionPool, reservation_id: int) -> bool:
    """Chuyển `reserved → dispatched` ngay trước khi gửi HTTP; idempotent với lần gọi lặp."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE copilot_budget_reservations
            SET call_state = 'dispatched'
            WHERE id = %s AND call_state = 'reserved' AND actual_usd IS NULL
            """,
            (reservation_id,),
        )
        return cur.rowcount == 1


async def _settle(
    pool: AsyncConnectionPool,
    reservation_id: int,
    *,
    call_state: str,
    actual_usd: Decimal | float | None,
    cost_unknown: bool,
) -> bool:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, month, amount_usd, actual_usd
            FROM copilot_budget_reservations
            WHERE id = %s
            FOR UPDATE
            """,
            (reservation_id,),
        )
        reservation = await cur.fetchone()
        if reservation is None or reservation["actual_usd"] is not None:
            return False
        await _settle_locked(cur, reservation, call_state, actual_usd, cost_unknown)
    return True


async def _settle_locked(
    cur: AsyncCursor, reservation: dict, call_state: str,
    actual_usd: Decimal | float | None, cost_unknown: bool,
) -> None:
    amount: Decimal = reservation["amount_usd"]
    actual = amount if cost_unknown or actual_usd is None else max(money(actual_usd), Decimal(0))
    await cur.execute(
        """
        UPDATE copilot_budget_months
        SET reserved_usd = reserved_usd - %s, spent_usd = spent_usd + %s, updated_at = now()
        WHERE month = %s
        """,
        (amount, actual, reservation["month"]),
    )
    await cur.execute(
        """
        UPDATE copilot_budget_reservations
        SET call_state = %s, actual_usd = %s, settled_at = now()
        WHERE id = %s
        """,
        (call_state, actual, reservation["id"]),
    )


async def settle_web_orphans(cur: AsyncCursor) -> list[int]:
    await cur.execute(
        """
        SELECT id, month, amount_usd FROM copilot_budget_reservations
        WHERE actual_usd IS NULL AND owner_kind IN ('run_call', 'companion_call')
        ORDER BY id FOR UPDATE
        """
    )
    rows = await cur.fetchall()
    for row in rows:
        await _settle_locked(cur, row, "uncertain_crash", None, True)
    return [row["id"] for row in rows]


async def settle_completed(
    pool: AsyncConnectionPool,
    reservation_id: int,
    *,
    actual_usd: Decimal | float | None,
    cost_unknown: bool = False,
) -> bool:
    """Quyết toán sau khi có phản hồi HTTP; thiếu `usage.cost` thì thu đủ 100% khoản đặt giữ."""
    return await _settle(
        pool,
        reservation_id,
        call_state="completed",
        actual_usd=actual_usd,
        cost_unknown=cost_unknown,
    )


async def settle_uncertain(pool: AsyncConnectionPool, reservation_id: int) -> bool:
    """Quyết toán bảo thủ khi timeout/đứt mạng sau `dispatched` hoặc đối soát sau restart."""
    return await _settle(
        pool,
        reservation_id,
        call_state="uncertain_crash",
        actual_usd=None,
        cost_unknown=True,
    )


async def get_month_budget(pool: AsyncConnectionPool, month: str) -> MonthlyBudget:
    validate_budget_month(month)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT month, spent_usd, reserved_usd, updated_at FROM copilot_budget_months WHERE month = %s",
            (month,),
        )
        row = await cur.fetchone()
    if row is None:
        return MonthlyBudget(
            month=month,
            spent_usd=Decimal("0.000000"),
            reserved_usd=Decimal("0.000000"),
            updated_at=None,
        )
    return MonthlyBudget(**row)


async def get_reservation(pool: AsyncConnectionPool, reservation_id: int) -> BudgetReservation | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, month, owner_kind, run_id, step_seq, attempt, companion_turn_id, eval_call_key,
                   call_state, amount_usd, actual_usd, settled_at, created_at
            FROM copilot_budget_reservations
            WHERE id = %s
            """,
            (reservation_id,),
        )
        row = await cur.fetchone()
    return BudgetReservation(**row) if row else None
