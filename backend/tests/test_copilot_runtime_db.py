"""Hợp đồng repository Copilot: vụ điều tra/bước/sự kiện SSE và ngân sách tháng (Ticket 01, runtime)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.db.copilot_budget import (
    budget_month,
    get_month_budget,
    get_reservation,
    mark_dispatched,
    reserve_call,
    settle_completed,
    settle_uncertain,
    validate_budget_month,
)
from traffic_law_chatbot.db.copilot_runs import (
    ActiveRunExists,
    ClosedCase,
    RestartReconciliation,
    RunNotFound,
    append_event,
    create_run,
    get_run,
    list_events_after,
    list_steps,
    reconcile_restart,
    record_step,
    request_cancel,
    resume_run,
    save_tool_usage,
    update_run,
)

HCM = ZoneInfo("Asia/Ho_Chi_Minh")
MONTH = "2026-12"
NEXT_MONTH = "2027-01"


def _create_case(database_url: str, key: str = "schedule-2026-W52") -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO copilot_cases (source_kind, schedule_key) VALUES ('schedule', %s) RETURNING id",
            (key,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_budget_month_uses_ho_chi_minh_boundary() -> None:
    clock = FakeClock(datetime(2026, 12, 31, 23, 59, 50, tzinfo=HCM))
    assert budget_month(clock, HCM) == MONTH
    clock.set(datetime(2027, 1, 1, 0, 0, 10, tzinfo=HCM))
    assert budget_month(clock, HCM) == NEXT_MONTH
    for invalid in ("2026-13", "2026-1", "202612", "abcd-01"):
        with pytest.raises(ValueError):
            validate_budget_month(invalid)


async def _wait_for_month_lock(pool: AsyncConnectionPool, expected: int, tasks: list[asyncio.Task[int | None]]) -> None:
    deadline = asyncio.get_running_loop().time() + 5
    async with pool.connection() as conn, conn.cursor() as cur:
        while True:
            for task in tasks:
                if task.done():
                    if (error := task.exception()) is not None:
                        raise error
                    raise AssertionError("reserve hoàn tất khi dòng tháng còn bị khoá")
            await cur.execute("SELECT pg_stat_clear_snapshot()")
            await cur.execute(
                """
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database()
                  AND wait_event_type = 'Lock'
                  AND query LIKE '%copilot_budget_months%'
                """
            )
            row = await cur.fetchone()
            if row is not None and int(row[0]) >= expected:
                return
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("reserve không chờ khoá dòng tháng như mong đợi")
            await asyncio.sleep(0.01)


def test_concurrent_reserves_near_limit_grant_exactly_one(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> list[int | None]:
        async with pool.connection() as seed:
            await seed.execute(
                "INSERT INTO copilot_budget_months (month, spent_usd, reserved_usd) VALUES (%s, 0, 0)",
                (MONTH,),
            )
        async with pool.connection() as locker:
            await locker.execute("SELECT 1 FROM copilot_budget_months WHERE month = %s FOR UPDATE", (MONTH,))
            tasks = [
                asyncio.create_task(
                    reserve_call(
                        pool,
                        month=MONTH,
                        owner_kind="companion_call",
                        companion_turn_id=f"turn-{index}",
                        amount_usd=Decimal("0.010"),
                        limit_usd=Decimal("0.010"),
                    )
                )
                for index in range(2)
            ]
            await _wait_for_month_lock(pool, expected=2, tasks=tasks)
            await locker.rollback()
            return list(await asyncio.gather(*tasks))

    results = run_with_pool(test_database_url, scenario)
    assert sorted(result is not None for result in results) == [False, True]

    async def inspect(pool: AsyncConnectionPool) -> tuple[object, int]:
        budget = await get_month_budget(pool, MONTH)
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT count(*) FROM copilot_budget_reservations WHERE month = %s", (MONTH,))
            row = await cur.fetchone()
        return budget, int(row[0]) if row else -1

    budget, reservation_count = run_with_pool(test_database_url, inspect)
    assert reservation_count == 1
    assert budget.spent_usd == Decimal("0.000000")
    assert budget.reserved_usd == Decimal("0.010000")


def test_settle_completed_is_idempotent_and_uses_pinned_month(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> dict[str, object]:
        run_id = await create_run(pool, case_id=case_id, engine_mode="agent")
        first = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=1,
            attempt=1,
            amount_usd=Decimal("0.020"),
            limit_usd=Decimal("2.00"),
        )
        second = await reserve_call(
            pool,
            month=NEXT_MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=2,
            attempt=1,
            amount_usd=Decimal("0.030"),
            limit_usd=Decimal("2.00"),
        )
        assert first is not None and second is not None
        assert await mark_dispatched(pool, first) is True
        assert await mark_dispatched(pool, first) is False
        assert await mark_dispatched(pool, second) is True
        assert await settle_completed(pool, first, actual_usd=Decimal("0.003")) is True
        # Lần quyết toán lặp lại không đổi chi phí đã chốt.
        assert await settle_completed(pool, first, actual_usd=Decimal("0.004")) is False
        # `cost_unknown`: thu đủ 100% khoản đặt giữ.
        assert await settle_completed(pool, second, actual_usd=None, cost_unknown=True) is True
        assert await settle_completed(pool, 999999, actual_usd=Decimal("0.001")) is False
        return {
            "first": await get_reservation(pool, first),
            "second": await get_reservation(pool, second),
            "month": await get_month_budget(pool, MONTH),
            "next_month": await get_month_budget(pool, NEXT_MONTH),
        }

    state = run_with_pool(test_database_url, scenario)
    first = state["first"]
    second = state["second"]
    assert first.call_state == "completed"
    assert first.month == MONTH
    assert first.actual_usd == Decimal("0.003000")
    assert first.settled_at is not None
    assert second.call_state == "completed"
    assert second.month == NEXT_MONTH
    assert second.actual_usd == Decimal("0.030000")
    month = state["month"]
    next_month = state["next_month"]
    assert (month.spent_usd, month.reserved_usd) == (Decimal("0.003000"), Decimal("0.000000"))
    assert (next_month.spent_usd, next_month.reserved_usd) == (Decimal("0.030000"), Decimal("0.000000"))


def test_settle_uncertain_charges_full_reserve_once(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> tuple[object, object, bool]:
        run_id = await create_run(pool, case_id=case_id, engine_mode="workflow")
        reservation_id = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=1,
            attempt=1,
            amount_usd=Decimal("0.040"),
            limit_usd=Decimal("2.00"),
        )
        assert reservation_id is not None
        assert await mark_dispatched(pool, reservation_id) is True
        assert await settle_uncertain(pool, reservation_id) is True
        assert await settle_uncertain(pool, reservation_id) is False
        return (
            await get_reservation(pool, reservation_id),
            await get_month_budget(pool, MONTH),
            await mark_dispatched(pool, reservation_id),
        )

    reservation, month, dispatched_after_settle = run_with_pool(test_database_url, scenario)
    assert reservation.call_state == "uncertain_crash"
    assert reservation.actual_usd == Decimal("0.040000")
    assert reservation.settled_at is not None
    assert (month.spent_usd, month.reserved_usd) == (Decimal("0.040000"), Decimal("0.000000"))
    assert dispatched_after_settle is False


def test_reserve_validates_owner_month_and_amount(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> int:
        with pytest.raises(ValueError):
            await reserve_call(
                pool,
                month=MONTH,
                owner_kind="other",
                companion_turn_id="turn-1",
                amount_usd=Decimal("0.01"),
                limit_usd=Decimal("1.00"),
            )
        with pytest.raises(ValueError):
            await reserve_call(
                pool,
                month=MONTH,
                owner_kind="run_call",
                amount_usd=Decimal("0.01"),
                limit_usd=Decimal("1.00"),
            )
        with pytest.raises(ValueError):
            await reserve_call(
                pool,
                month="2026-13",
                owner_kind="companion_call",
                companion_turn_id="turn-1",
                amount_usd=Decimal("0.01"),
                limit_usd=Decimal("1.00"),
            )
        with pytest.raises(ValueError):
            await reserve_call(
                pool,
                month=MONTH,
                owner_kind="companion_call",
                companion_turn_id="turn-1",
                amount_usd=Decimal("0"),
                limit_usd=Decimal("1.00"),
            )
        reservation_id = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="eval_call",
            eval_call_key="eval-case-01",
            amount_usd=Decimal("0.0123456"),
            limit_usd=Decimal("2.00"),
        )
        assert reservation_id is not None
        return reservation_id

    reservation_id = run_with_pool(test_database_url, scenario)

    async def inspect(pool: AsyncConnectionPool) -> tuple[object, object]:
        return await get_reservation(pool, reservation_id), await get_month_budget(pool, MONTH)

    reservation, month = run_with_pool(test_database_url, inspect)
    # ROUND_CEILING tới 0.000001: không hạ thấp nghĩa vụ chi phí.
    assert reservation.amount_usd == Decimal("0.012346")
    assert reservation.eval_call_key == "eval-case-01"
    assert reservation.owner_kind == "eval_call"
    assert reservation.attempt == 1
    assert reservation.call_state == "reserved"
    assert reservation.actual_usd is None
    assert (month.spent_usd, month.reserved_usd) == (Decimal("0.000000"), Decimal("0.012346"))


def test_resume_once_and_never_start_closed_case(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> None:
        run_id = await create_run(pool, case_id=case_id, engine_mode="agent")
        usage = {"search_calls": 3, "fetch_calls": 5}
        await save_tool_usage(pool, run_id, usage)
        await request_cancel(pool, run_id)
        await update_run(pool, run_id, status="paused_restart", state_json={"step_count": 1})
        results = await asyncio.gather(resume_run(pool, run_id), resume_run(pool, run_id))
        winner, = [result for result in results if result is not None]
        assert winner.cancel_requested_at is None
        assert winner.state_json == {"step_count": 1, "tool_usage": usage}
        await update_run(pool, run_id, status="paused_restart")
        async with pool.connection() as conn:
            await conn.execute("UPDATE copilot_cases SET closed_at=now(), status='closed' WHERE id=%s", (case_id,))
        assert await resume_run(pool, run_id) is None
        with pytest.raises(ClosedCase):
            await create_run(pool, case_id=case_id, engine_mode="workflow")

    run_with_pool(test_database_url, scenario)


def test_create_run_single_active_and_lifecycle_updates(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> None:
        first = await create_run(pool, case_id=case_id, engine_mode="agent", state_json={"excerpt_id": 7})
        created = await get_run(pool, first)
        assert created is not None
        assert created.case_id == case_id
        assert created.engine_mode == "agent"
        assert created.status == "running"
        assert created.step_count == 0
        assert created.tool_call_count == 0
        assert created.cost_usd == Decimal("0.000000")
        assert created.cost_unknown is False
        assert created.last_call_uncertain is False
        assert created.state_json == {"excerpt_id": 7}
        assert created.draft_json is None
        assert created.cancel_requested_at is None

        with pytest.raises(ActiveRunExists):
            await create_run(pool, case_id=case_id, engine_mode="workflow")

        updated = await update_run(
            pool,
            first,
            status="draft_ready",
            step_count=2,
            tool_call_count=1,
            cost_usd=Decimal("0.005"),
            cost_unknown=True,
            last_call_uncertain=True,
            state_json={"excerpt_id": 7, "step_seq": 2},
            draft_json={"verdict": "unverified"},
        )
        assert updated is not None
        assert updated.status == "draft_ready"
        assert updated.step_count == 2
        assert updated.tool_call_count == 1
        assert updated.cost_usd == Decimal("0.005000")
        assert updated.cost_unknown is True
        assert updated.last_call_uncertain is True
        assert updated.state_json == {"excerpt_id": 7, "step_seq": 2}
        assert updated.draft_json == {"verdict": "unverified"}

        second = await create_run(pool, case_id=case_id, engine_mode="workflow")
        with pytest.raises(ActiveRunExists):
            await update_run(pool, first, status="running")

        stopped = await request_cancel(pool, second)
        assert stopped is not None
        assert stopped.cancel_requested_at is not None
        repeated = await request_cancel(pool, second)
        assert repeated is not None
        assert repeated.cancel_requested_at == stopped.cancel_requested_at

        with pytest.raises(ValueError):
            await update_run(pool, second, status="unknown")
        with pytest.raises(ValueError):
            await update_run(pool, second, step_count=-1)
        with pytest.raises(ValueError):
            await create_run(pool, case_id=case_id, engine_mode="unknown")
        assert await get_run(pool, 999999) is None
        assert await update_run(pool, 999999, status="stopped") is None
        assert await request_cancel(pool, 999999) is None

        unchanged = await update_run(pool, second)
        assert unchanged is not None
        assert unchanged.status == "running"

    run_with_pool(test_database_url, scenario)


def test_steps_and_events_keep_independent_monotonic_sequences(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> None:
        run_id = await create_run(pool, case_id=case_id, engine_mode="workflow")
        step_one = await record_step(
            pool,
            run_id,
            step_seq=1,
            node_name="load_case_and_corpus",
            status="completed",
            latency_ms=12,
            summary_json={"note": "ok"},
        )
        event_one = await append_event(pool, run_id, "step_started", {"step_seq": 1})
        event_two = await append_event(pool, run_id, "step_completed", {"step_seq": 1})
        step_two = await record_step(
            pool,
            run_id,
            step_seq=2,
            node_name="execute_tools",
            tool_name="corpus_lookup",
            status="completed",
            latency_ms=5,
            cost_usd=Decimal("0.001"),
        )
        event_three = await append_event(pool, run_id, "step_completed", {"step_seq": 2})

        steps = await list_steps(pool, run_id)
        assert [step.id for step in steps] == [step_one, step_two]
        assert [step.step_seq for step in steps] == [1, 2]
        assert steps[0].summary_json == {"note": "ok"}
        assert steps[1].tool_name == "corpus_lookup"
        assert steps[1].cost_usd == Decimal("0.001000")

        assert [event.event_seq for event in (event_one, event_two, event_three)] == [1, 2, 3]
        assert event_one.payload_json == {"step_seq": 1}
        replay = await list_events_after(pool, run_id, after_seq=1)
        assert [(event.event_seq, event.event_type) for event in replay] == [
            (2, "step_completed"),
            (3, "step_completed"),
        ]
        assert await list_events_after(pool, run_id, after_seq=3) == []
        with pytest.raises(RunNotFound):
            await append_event(pool, 999999, "done")

    run_with_pool(test_database_url, scenario)


def test_concurrent_append_event_keeps_unique_monotonic_sequence(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def scenario(pool: AsyncConnectionPool) -> tuple[int, list[int]]:
        run_id = await create_run(pool, case_id=case_id, engine_mode="agent")
        events = await asyncio.gather(
            *(append_event(pool, run_id, "budget_update", {"index": index}) for index in range(5))
        )
        return run_id, [event.event_seq for event in events]

    run_id, sequences = run_with_pool(test_database_url, scenario)
    assert sorted(sequences) == [1, 2, 3, 4, 5]

    async def replay(pool: AsyncConnectionPool) -> list[int]:
        return [event.event_seq for event in await list_events_after(pool, run_id)]

    assert run_with_pool(test_database_url, replay) == [1, 2, 3, 4, 5]


def test_reconcile_restart_pauses_running_settles_orphans_and_is_repeatable(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def setup(pool: AsyncConnectionPool) -> dict[str, int]:
        run_id = await create_run(pool, case_id=case_id, engine_mode="workflow", state_json={"excerpt_id": 42})
        dispatched = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=1,
            attempt=1,
            amount_usd=Decimal("0.010"),
            limit_usd=Decimal("2.00"),
        )
        assert dispatched is not None
        assert await mark_dispatched(pool, dispatched)
        companion = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="companion_call",
            companion_turn_id="turn-1",
            amount_usd=Decimal("0.005"),
            limit_usd=Decimal("2.00"),
        )
        assert companion is not None
        next_month = await reserve_call(
            pool,
            month=NEXT_MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=2,
            attempt=1,
            amount_usd=Decimal("0.020"),
            limit_usd=Decimal("2.00"),
        )
        assert next_month is not None
        assert await mark_dispatched(pool, next_month)
        settled = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="eval_call",
            eval_call_key="case-1",
            amount_usd=Decimal("0.002"),
            limit_usd=Decimal("2.00"),
        )
        assert settled is not None
        assert await mark_dispatched(pool, settled)
        assert await settle_completed(pool, settled, actual_usd=Decimal("0.001"))
        live_eval = await reserve_call(
            pool, month="2027-02", owner_kind="eval_call", eval_call_key="case-2",
            amount_usd=Decimal("0.003"), limit_usd=Decimal("2.00"),
        )
        assert live_eval and await mark_dispatched(pool, live_eval)
        return {
            "run_id": run_id,
            "dispatched": dispatched,
            "companion": companion,
            "next_month": next_month,
            "settled": settled,
        }

    ids = run_with_pool(test_database_url, setup)
    summary = run_with_pool(test_database_url, reconcile_restart)
    assert summary == RestartReconciliation(
        paused_run_ids=(ids["run_id"],),
        uncertain_run_ids=(ids["run_id"],),
        settled_reservation_ids=(ids["dispatched"], ids["companion"], ids["next_month"]),
    )

    async def inspect(pool: AsyncConnectionPool) -> tuple[object, object, object]:
        run = await get_run(pool, ids["run_id"])
        month = await get_month_budget(pool, MONTH)
        next_month = await get_month_budget(pool, NEXT_MONTH)
        return run, month, next_month

    run, month, next_month = run_with_pool(test_database_url, inspect)
    assert run.status == "paused_restart"
    assert run.last_call_uncertain is True
    assert run.state_json == {"excerpt_id": 42}
    assert (month.spent_usd, month.reserved_usd) == (Decimal("0.016000"), Decimal("0.000000"))
    assert (next_month.spent_usd, next_month.reserved_usd) == (Decimal("0.020000"), Decimal("0.000000"))

    with psycopg.connect(test_database_url) as conn:
        rows = conn.execute(
            """
            SELECT id, call_state, amount_usd, actual_usd, settled_at
            FROM copilot_budget_reservations ORDER BY id
            """
        ).fetchall()
    by_id = {int(row[0]): row for row in rows}
    for settled_id in (ids["dispatched"], ids["companion"], ids["next_month"]):
        row = by_id[settled_id]
        assert row[1] == "uncertain_crash"
        assert row[3] == row[2]
        assert row[4] is not None
    completed = by_id[ids["settled"]]
    assert completed[1] == "completed"
    assert completed[3] == Decimal("0.001000")

    # Chạy lại an toàn: không quyết toán lần hai.
    again = run_with_pool(test_database_url, reconcile_restart)
    assert again == RestartReconciliation(paused_run_ids=(), uncertain_run_ids=(), settled_reservation_ids=())
    month_again, next_month_again = run_with_pool(
        test_database_url,
        lambda pool: asyncio.gather(get_month_budget(pool, MONTH), get_month_budget(pool, NEXT_MONTH)),
    )
    assert (month_again.spent_usd, month_again.reserved_usd) == (Decimal("0.016000"), Decimal("0.000000"))
    assert (next_month_again.spent_usd, next_month_again.reserved_usd) == (Decimal("0.020000"), Decimal("0.000000"))


def test_reconcile_restart_reserved_only_is_not_uncertain(test_database_url: str) -> None:
    case_id = _create_case(test_database_url)

    async def setup(pool: AsyncConnectionPool) -> tuple[int, int]:
        run_id = await create_run(pool, case_id=case_id, engine_mode="agent")
        reservation_id = await reserve_call(
            pool,
            month=MONTH,
            owner_kind="run_call",
            run_id=run_id,
            step_seq=1,
            attempt=1,
            amount_usd=Decimal("0.007"),
            limit_usd=Decimal("2.00"),
        )
        assert reservation_id is not None
        return run_id, reservation_id

    run_id, reservation_id = run_with_pool(test_database_url, setup)
    summary = run_with_pool(test_database_url, reconcile_restart)
    assert summary == RestartReconciliation(
        paused_run_ids=(run_id,),
        uncertain_run_ids=(),
        settled_reservation_ids=(reservation_id,),
    )

    async def inspect(pool: AsyncConnectionPool) -> tuple[object, object, object]:
        return (
            await get_run(pool, run_id),
            await get_reservation(pool, reservation_id),
            await get_month_budget(pool, MONTH),
        )

    run, reservation, month = run_with_pool(test_database_url, inspect)
    assert run.status == "paused_restart"
    assert run.last_call_uncertain is False
    assert reservation.call_state == "uncertain_crash"
    assert reservation.actual_usd == Decimal("0.007000")
    assert (month.spent_usd, month.reserved_usd) == (Decimal("0.007000"), Decimal("0.000000"))
