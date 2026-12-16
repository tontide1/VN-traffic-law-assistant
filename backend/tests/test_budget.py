"""Budget Guard trên PostgreSQL thật: đặt giữ nguyên tử, quyết toán idempotent, dọn mồ côi (P4-04)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from tests.support import run_with_pool
from traffic_law_chatbot.db.budget import DuplicateBudgetReservation, release_orphans, reserve, settle

DAY = date(2026, 12, 6)
NEXT_DAY = date(2026, 12, 7)
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
AMOUNT = Decimal("0.005")


def _seed_budget_day(database_url: str) -> None:
    """Tạo sẵn dòng ngày để hai reserve không bị block ở `INSERT ... ON CONFLICT`."""
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO budget_days (day) VALUES (%s) ON CONFLICT (day) DO NOTHING", (DAY,))


def _trace_id(database_url: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute("INSERT INTO traces (question, status) VALUES ('câu hỏi', 'error') RETURNING id").fetchone()
    assert row is not None
    return int(row[0])


def _state(database_url: str, day: date) -> tuple[Decimal, Decimal] | None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute("SELECT spent_usd, reserved_usd FROM budget_days WHERE day = %s", (day,)).fetchone()
    return (row[0], row[1]) if row else None


def _reservations(database_url: str) -> dict[int, dict[str, object]]:
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            """
            SELECT trace_id, day, amount_usd, settled_at, actual_usd
            FROM budget_reservations
            ORDER BY trace_id
            """
        ).fetchall()
    return {
        int(trace_id): {"day": day, "amount": amount, "settled_at": settled_at, "actual": actual}
        for trace_id, day, amount, settled_at, actual in rows
    }


def _age_reservation(database_url: str, trace_id: int, created_at: datetime) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "UPDATE budget_reservations SET created_at = %s WHERE trace_id = %s",
            (created_at, trace_id),
        )


def test_reserve_grants_within_limit_and_refuses_when_full(test_database_url: str) -> None:
    first, second, third = (_trace_id(test_database_url) for _ in range(3))

    async def scenario(pool: AsyncConnectionPool) -> list[bool]:
        return [
            await reserve(pool, trace_id=first, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("0.010")),
            await reserve(pool, trace_id=second, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("0.010")),
            await reserve(pool, trace_id=third, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("0.010")),
        ]

    assert run_with_pool(test_database_url, scenario) == [True, True, False]
    assert _state(test_database_url, DAY) == (Decimal("0.000000"), Decimal("0.010000"))
    reservations = _reservations(test_database_url)
    assert set(reservations) == {first, second}
    assert {entry["amount"] for entry in reservations.values()} == {AMOUNT}
    assert all(entry["day"] == DAY and entry["settled_at"] is None for entry in reservations.values())


async def _wait_until_lock_waits(pool: AsyncConnectionPool, expected: int, tasks: list[asyncio.Task[bool]]) -> None:
    """Chờ đủ `expected` backend đang chờ khoá ở chính `UPDATE budget_days`, hoặc lỗi sớm."""
    deadline = asyncio.get_running_loop().time() + 5
    async with pool.connection() as conn, conn.cursor() as cur:
        while True:
            for task in tasks:
                if task.done():
                    if (error := task.exception()) is not None:
                        raise error
                    raise AssertionError("reserve hoàn tất khi dòng ngày còn bị khoá")
            # `pg_stat_activity` đọc theo snapshot giao dịch; xoá mỗi vòng để thấy worker mới chờ khoá.
            await cur.execute("SELECT pg_stat_clear_snapshot()")
            await cur.execute(
                """
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database()
                  AND wait_event_type = 'Lock'
                  AND query LIKE '%UPDATE budget_days%'
                """
            )
            row = await cur.fetchone()
            if row is not None and int(row[0]) >= expected:
                return
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("reserve không chờ khoá dòng ngày như mong đợi")
            await asyncio.sleep(0.01)


def test_concurrent_reserves_with_one_slot_grant_exactly_one(test_database_url: str) -> None:
    first, second = (_trace_id(test_database_url) for _ in range(2))
    _seed_budget_day(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> list[bool]:
        # Giữ khoá dòng ngày để cả hai reserve đọc/ghi xong phần trước khoá rồi mới được xử lý tiếp;
        # đây là đúng khe race mà `UPDATE ... WHERE spent + reserved + est <= limit` phải chặn.
        async with pool.connection() as locker:
            await locker.execute("SELECT 1 FROM budget_days WHERE day = %s FOR UPDATE", (DAY,))
            tasks = [
                asyncio.create_task(reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT))
                for trace_id in (first, second)
            ]
            await _wait_until_lock_waits(pool, expected=2, tasks=tasks)
            await locker.rollback()
            return await asyncio.gather(*tasks)

    results = run_with_pool(test_database_url, scenario)
    assert sorted(results) == [False, True]
    assert _state(test_database_url, DAY) == (Decimal("0.000000"), AMOUNT)
    reservations = _reservations(test_database_url)
    assert [entry["amount"] for entry in reservations.values()] == [AMOUNT]


def test_duplicate_reserve_does_not_leave_budget_held_after_settlement(test_database_url: str) -> None:
    trace_id = _trace_id(test_database_url)
    actual = Decimal("0.003")

    async def scenario(pool: AsyncConnectionPool) -> None:
        assert await reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)
        with pytest.raises(DuplicateBudgetReservation):
            await reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)
        # Retry vắt qua nửa đêm không thể đặt giữ lần hai vào ngày mới.
        with pytest.raises(DuplicateBudgetReservation):
            await reserve(pool, trace_id=trace_id, day=NEXT_DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)
        await settle(pool, trace_id=trace_id, actual_cost_usd=actual)

    run_with_pool(test_database_url, scenario)
    assert _state(test_database_url, DAY) == (actual, Decimal(0))
    assert _state(test_database_url, NEXT_DAY) is None


def test_settle_moves_reserved_to_spent_once(test_database_url: str) -> None:
    trace_id, no_reservation = (_trace_id(test_database_url) for _ in range(2))

    async def scenario(pool: AsyncConnectionPool) -> None:
        await reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        await settle(pool, trace_id=trace_id, actual_cost_usd=Decimal("0.003"))
        # Lần hai phải là no-op nhờ `actual_usd`, kể cả khi báo chi phí khác.
        await settle(pool, trace_id=trace_id, actual_cost_usd=Decimal("0.004"))
        # Trace không có đặt giữ: no-op, không tạo dòng ngân sách.
        await settle(pool, trace_id=no_reservation, actual_cost_usd=Decimal("0.004"))

    run_with_pool(test_database_url, scenario)
    assert _state(test_database_url, DAY) == (Decimal("0.003000"), Decimal("0.000000"))
    reservations = _reservations(test_database_url)
    assert set(reservations) == {trace_id}
    assert reservations[trace_id]["actual"] == Decimal("0.003000")
    assert reservations[trace_id]["settled_at"] is not None


def test_release_orphans_only_expires_stale_unsettled_reservations(test_database_url: str) -> None:
    stale, recent, settled = (_trace_id(test_database_url) for _ in range(3))

    async def prepare(pool: AsyncConnectionPool) -> None:
        for trace_id in (stale, recent, settled):
            assert await reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        await settle(pool, trace_id=settled, actual_cost_usd=Decimal("0.000"))

    async def cleanup(pool: AsyncConnectionPool) -> tuple[int, int]:
        return (
            await release_orphans(pool, now=NOW, older_than_seconds=60),
            await release_orphans(pool, now=NOW, older_than_seconds=60),
        )

    run_with_pool(test_database_url, prepare)
    _age_reservation(test_database_url, stale, NOW - timedelta(seconds=120))
    _age_reservation(test_database_url, settled, NOW - timedelta(seconds=120))
    _age_reservation(test_database_url, recent, NOW - timedelta(seconds=10))
    assert run_with_pool(test_database_url, cleanup) == (1, 0)

    reservations = _reservations(test_database_url)
    assert reservations[stale]["settled_at"] is not None
    assert reservations[stale]["actual"] is None
    assert reservations[recent]["settled_at"] is None
    assert reservations[settled]["actual"] == Decimal("0.000000")
    assert _state(test_database_url, DAY) == (Decimal("0.000000"), Decimal("0.005000"))


def test_settle_after_orphan_cleanup_only_adds_spent(test_database_url: str) -> None:
    trace_id = _trace_id(test_database_url)

    async def hold(pool: AsyncConnectionPool) -> None:
        assert await reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))

    async def cleanup(pool: AsyncConnectionPool) -> None:
        assert await release_orphans(pool, now=NOW, older_than_seconds=60) == 1

    async def late_settle(pool: AsyncConnectionPool) -> None:
        await settle(pool, trace_id=trace_id, actual_cost_usd=Decimal("0.002"))

    # Đặt giữ rồi mới làm cũ `created_at` để vòng dọn thấy đúng bản ghi mồ côi.
    run_with_pool(test_database_url, hold)
    _age_reservation(test_database_url, trace_id, NOW - timedelta(seconds=120))
    run_with_pool(test_database_url, cleanup)
    run_with_pool(test_database_url, late_settle)

    assert _state(test_database_url, DAY) == (Decimal("0.002000"), Decimal("0.000000"))
    reservation = _reservations(test_database_url)[trace_id]
    assert reservation["actual"] == Decimal("0.002000")
    assert reservation["settled_at"] is not None


def test_settle_books_cost_on_the_reserved_day_not_today(test_database_url: str) -> None:
    yesterday, today = (_trace_id(test_database_url) for _ in range(2))

    async def scenario(pool: AsyncConnectionPool) -> None:
        # Lượt bắt đầu trước nửa đêm, quyết toán sau nửa đêm.
        assert await reserve(pool, trace_id=yesterday, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        assert await reserve(pool, trace_id=today, day=NEXT_DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        await settle(pool, trace_id=yesterday, actual_cost_usd=Decimal("0.002"))
        await settle(pool, trace_id=today, actual_cost_usd=Decimal("0.001"))

    run_with_pool(test_database_url, scenario)
    assert _state(test_database_url, DAY) == (Decimal("0.002000"), Decimal("0.000000"))
    assert _state(test_database_url, NEXT_DAY) == (Decimal("0.001000"), Decimal("0.000000"))


def test_actual_above_reserve_overspends_without_negative_reserved(test_database_url: str) -> None:
    overdrawn, later = (_trace_id(test_database_url) for _ in range(2))

    async def scenario(pool: AsyncConnectionPool) -> list[bool]:
        assert await reserve(pool, trace_id=overdrawn, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)
        await settle(pool, trace_id=overdrawn, actual_cost_usd=0.02)
        # Chi phí thật vượt trần: trần chỉ chặn đặt giữ, không hoàn lại phần đã chi.
        return [await reserve(pool, trace_id=later, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)]

    assert run_with_pool(test_database_url, scenario) == [False]
    assert _state(test_database_url, DAY) == (Decimal("0.020000"), Decimal("0.000000"))
    assert _reservations(test_database_url)[overdrawn]["actual"] == Decimal("0.020000")


def _mcp_call_id(database_url: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO mcp_calls (principal_kind, tool_name, status)
            VALUES ('ip', 'search_traffic_law', 'running')
            RETURNING id
            """
        ).fetchone()
    assert row is not None
    return int(row[0])


def _mcp_reservation(database_url: str, mcp_call_id: int) -> dict[str, object] | None:
    with psycopg.connect(database_url, row_factory=psycopg.rows.dict_row) as conn:
        row = conn.execute(
            """
            SELECT trace_id, mcp_call_id, day, amount_usd, settled_at, actual_usd
            FROM budget_reservations
            WHERE mcp_call_id = %s
            """,
            (mcp_call_id,),
        ).fetchone()
    return dict(row) if row else None


def _age_mcp_reservation(database_url: str, mcp_call_id: int, created_at: datetime) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "UPDATE budget_reservations SET created_at = %s WHERE mcp_call_id = %s",
            (created_at, mcp_call_id),
        )


def test_mcp_owner_reserve_settle_once_on_original_day_and_reject_duplicate(test_database_url: str) -> None:
    call_id = _mcp_call_id(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> None:
        assert await reserve(pool, mcp_call_id=call_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        # Trùng chủ sở hữu MCP phải ném lỗi kể cả khi đổi ngày (vắt qua nửa đêm).
        with pytest.raises(DuplicateBudgetReservation):
            await reserve(pool, mcp_call_id=call_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        with pytest.raises(DuplicateBudgetReservation):
            await reserve(pool, mcp_call_id=call_id, day=NEXT_DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))
        await settle(pool, mcp_call_id=call_id, actual_cost_usd=Decimal("0.003"))
        await settle(pool, mcp_call_id=call_id, actual_cost_usd=Decimal("0.004"))

    run_with_pool(test_database_url, scenario)
    assert _state(test_database_url, DAY) == (Decimal("0.003000"), Decimal("0.000000"))
    assert _state(test_database_url, NEXT_DAY) is None
    reservation = _mcp_reservation(test_database_url, call_id)
    assert reservation is not None
    assert reservation["trace_id"] is None
    assert reservation["day"] == DAY
    assert reservation["amount_usd"] == AMOUNT
    assert reservation["actual_usd"] == Decimal("0.003000")
    assert reservation["settled_at"] is not None


def test_concurrent_chat_and_mcp_reserves_last_slot_grant_exactly_one(test_database_url: str) -> None:
    trace_id = _trace_id(test_database_url)
    call_id = _mcp_call_id(test_database_url)
    _seed_budget_day(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> list[bool]:
        async with pool.connection() as locker:
            await locker.execute("SELECT 1 FROM budget_days WHERE day = %s FOR UPDATE", (DAY,))
            tasks = [
                asyncio.create_task(reserve(pool, trace_id=trace_id, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)),
                asyncio.create_task(reserve(pool, mcp_call_id=call_id, day=DAY, amount_usd=AMOUNT, limit_usd=AMOUNT)),
            ]
            await _wait_until_lock_waits(pool, expected=2, tasks=tasks)
            await locker.rollback()
            return await asyncio.gather(*tasks)

    results = run_with_pool(test_database_url, scenario)
    assert sorted(results) == [False, True]
    assert _state(test_database_url, DAY) == (Decimal("0.000000"), AMOUNT)
    with psycopg.connect(test_database_url) as conn:
        rows = conn.execute("SELECT trace_id, mcp_call_id FROM budget_reservations").fetchall()
    assert len(rows) == 1
    assert rows[0] in {(trace_id, None), (None, call_id)}


def test_orphan_cleanup_and_late_settle_mcp_reservation_only_adds_spent_once(test_database_url: str) -> None:
    call_id = _mcp_call_id(test_database_url)

    async def hold(pool: AsyncConnectionPool) -> None:
        assert await reserve(pool, mcp_call_id=call_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))

    async def cleanup(pool: AsyncConnectionPool) -> None:
        assert await release_orphans(pool, now=NOW, older_than_seconds=60) == 1

    async def late_settle(pool: AsyncConnectionPool) -> None:
        await settle(pool, mcp_call_id=call_id, actual_cost_usd=Decimal("0.002"))
        await settle(pool, mcp_call_id=call_id, actual_cost_usd=Decimal("0.003"))

    run_with_pool(test_database_url, hold)
    _age_mcp_reservation(test_database_url, call_id, NOW - timedelta(seconds=120))
    run_with_pool(test_database_url, cleanup)
    run_with_pool(test_database_url, late_settle)

    assert _state(test_database_url, DAY) == (Decimal("0.002000"), Decimal("0.000000"))
    reservation = _mcp_reservation(test_database_url, call_id)
    assert reservation is not None
    assert reservation["actual_usd"] == Decimal("0.002000")
    assert reservation["settled_at"] is not None


def test_deleting_mcp_call_with_open_reservation_is_blocked(test_database_url: str) -> None:
    call_id = _mcp_call_id(test_database_url)

    async def hold(pool: AsyncConnectionPool) -> None:
        assert await reserve(pool, mcp_call_id=call_id, day=DAY, amount_usd=AMOUNT, limit_usd=Decimal("1"))

    run_with_pool(test_database_url, hold)
    with psycopg.connect(test_database_url) as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute("DELETE FROM mcp_calls WHERE id = %s", (call_id,))
        conn.rollback()
