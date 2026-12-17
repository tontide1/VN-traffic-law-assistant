"""Admission MCP Chặng 1: quota nguyên tử, đồng thời, deadline, huỷ, mồ côi và xoá tài khoản."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from tests.mcp_support import (
    MCP_HEADERS,
    async_mcp_client,
    call_tool_async,
    call_tool_sync,
    make_mcp_app,
    mcp_call_rows,
    pipeline_with_mcp,
    structured,
    sync_mcp_client,
    table_count,
    tools_call_body,
)
from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.db.mcp_calls import McpCallRepository
from traffic_law_chatbot.mcp.execution import (
    AdmissionGrant,
    AdmissionRefusal,
    McpAdmission,
    McpLimits,
    McpPrincipal,
)

EXPECTED_INVALID_ERROR = "invalid_input"
EXPECTED_RATE_LIMITED_ERROR = "rate_limited"
EXPECTED_TIMEOUT_ERROR = "timeout"


def _count_calls(database_url: str, *, status: str | None = None) -> int:
    with psycopg.connect(database_url) as conn:
        if status is None:
            return int(conn.execute("SELECT count(*) FROM mcp_calls").fetchone()[0])
        return int(conn.execute("SELECT count(*) FROM mcp_calls WHERE status = %s", (status,)).fetchone()[0])


def _count_status(database_url: str, status: str) -> int:
    return _count_calls(database_url, status=status)


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await asyncio.to_thread(predicate):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("quá hạn chờ điều kiện kiểm thử")


def _tool_error_code(result: dict[str, Any]) -> str:
    return str(structured(result)["error_code"])


@pytest.mark.parametrize("auth_mode", ["none", "static_token"])
def test_ip_quota_window_slides_hourly_and_errors_do_not_extend_it(
    seeded_database: str,
    fake_clock: FakeClock,
    auth_mode: str,
) -> None:
    app = make_mcp_app(
        seeded_database,
        auth_mode=auth_mode,
        clock=fake_clock,
        mcp_ip_hourly_quota=2,
    )
    with sync_mcp_client(app) as client:
        first = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)
        second = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)
        refused = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)

        assert first["isError"] is False
        assert second["isError"] is False
        assert refused["isError"] is True
        assert _tool_error_code(refused) == EXPECTED_RATE_LIMITED_ERROR
        assert table_count(seeded_database, "mcp_calls") == 2
        assert table_count(seeded_database, "traces") == 0

        fake_clock.advance(minutes=30)
        invalid = call_tool_sync(client, "list_documents", {"status": "khong-hop-le"}, auth_mode=auth_mode)
        still_refused = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)
        assert _tool_error_code(invalid) == EXPECTED_INVALID_ERROR
        assert _tool_error_code(still_refused) == EXPECTED_RATE_LIMITED_ERROR
        assert table_count(seeded_database, "mcp_calls") == 2
        assert table_count(seeded_database, "traces") == 0

        fake_clock.advance(minutes=31)
        after_window = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)
        assert after_window["isError"] is False
        rows = mcp_call_rows(seeded_database)
        expected_principal = "ip" if auth_mode == "none" else "static_token"
        assert [row["status"] for row in rows] == ["ok", "ok", "ok"]
        assert {row["principal_kind"] for row in rows} == {expected_principal}
        assert all(row["latency_ms"] >= 0 for row in rows)
        assert rows[2]["created_at"] == fake_clock.now()


def test_concurrent_last_quota_slot_admits_exactly_one(seeded_database: str) -> None:
    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            mcp_ip_hourly_quota=1,
        )
        async with app.router.lifespan_context(app), async_mcp_client(app) as client:
            return await asyncio.gather(
                call_tool_async(client, "list_documents", {}, request_id=1),
                call_tool_async(client, "list_documents", {}, request_id=2),
            )

    first, second = asyncio.run(scenario())
    results = [first, second]
    assert sum(1 for result in results if result["isError"] is False) == 1
    refused = next(result for result in results if result["isError"] is True)
    assert _tool_error_code(refused) == EXPECTED_RATE_LIMITED_ERROR
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"


def test_per_principal_limit_three_blocks_fourth_while_queries_are_blocked(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    lock_conn = psycopg.connect(seeded_database)

    async def scenario() -> list[dict[str, Any]]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            clock=fake_clock,
            max_concurrent_mcp=10,
            mcp_ip_hourly_quota=100,
            pipeline=pipeline_with_mcp(
                call_deadline_seconds=5.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        async with app.router.lifespan_context(app):
            lock_conn.execute("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE")
            try:
                async with async_mcp_client(app) as client:
                    tasks = [
                        asyncio.create_task(
                            call_tool_async(client, "list_documents", {}, request_id=request_id)
                        )
                        for request_id in range(1, 4)
                    ]
                    await _wait_until(lambda: _count_status(seeded_database, "running") == 3)
                    fourth = await call_tool_async(client, "list_documents", {}, request_id=4)
                    assert fourth["isError"] is True
                    assert _tool_error_code(fourth) == EXPECTED_RATE_LIMITED_ERROR
                    assert await asyncio.to_thread(_count_status, seeded_database, "running") == 3
                    assert await asyncio.to_thread(_count_calls, seeded_database) == 3
                    lock_conn.rollback()
                    return await asyncio.gather(*tasks)
            finally:
                lock_conn.rollback()

    try:
        results = asyncio.run(scenario())
    finally:
        lock_conn.rollback()
        lock_conn.close()
    assert all(result["isError"] is False for result in results)
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 3
    assert all(row["status"] == "ok" for row in rows)
    assert table_count(seeded_database, "traces") == 0


def test_global_slot_timeout_returns_rate_limited_and_releases_slot(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    lock_conn = psycopg.connect(seeded_database)

    async def scenario() -> tuple[dict[str, Any], float, dict[str, Any]]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            clock=fake_clock,
            max_concurrent_mcp=1,
            mcp_ip_hourly_quota=100,
            pipeline=pipeline_with_mcp(
                call_deadline_seconds=5.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        async with app.router.lifespan_context(app):
            lock_conn.execute("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE")
            try:
                async with async_mcp_client(app) as client:
                    first_task = asyncio.create_task(call_tool_async(client, "list_documents", {}, request_id=1))
                    await _wait_until(lambda: _count_status(seeded_database, "running") == 1)
                    started_wait = time.monotonic()
                    second = await call_tool_async(client, "list_documents", {}, request_id=2)
                    elapsed = time.monotonic() - started_wait
                    assert second["isError"] is True
                    assert _tool_error_code(second) == EXPECTED_RATE_LIMITED_ERROR
                    assert elapsed < 2.0
                    assert await asyncio.to_thread(_count_calls, seeded_database) == 1
                    lock_conn.rollback()
                    first = await asyncio.wait_for(first_task, timeout=3.0)
                    third = await call_tool_async(client, "list_documents", {}, request_id=3)
                    return first, elapsed, third
            finally:
                lock_conn.rollback()

    try:
        first, elapsed, third = asyncio.run(scenario())
    finally:
        lock_conn.rollback()
        lock_conn.close()
    assert first["isError"] is False
    assert third["isError"] is False
    assert elapsed >= 0.04
    rows = mcp_call_rows(seeded_database)
    assert [row["status"] for row in rows] == ["ok", "ok"]


def test_overall_deadline_writes_timeout_row_and_releases_slot(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    lock_conn = psycopg.connect(seeded_database)

    async def scenario() -> dict[str, Any]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            clock=fake_clock,
            max_concurrent_mcp=1,
            mcp_ip_hourly_quota=100,
            pipeline=pipeline_with_mcp(
                call_deadline_seconds=0.4,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=0.3,
            ),
        )
        async with app.router.lifespan_context(app):
            lock_conn.execute("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE")
            try:
                async with async_mcp_client(app) as client:
                    timed_out = await call_tool_async(client, "list_documents", {}, request_id=1)
                    lock_conn.rollback()
                    after_timeout = await call_tool_async(client, "list_documents", {}, request_id=2)
                    assert after_timeout["isError"] is False
                    return timed_out
            finally:
                lock_conn.rollback()

    try:
        timed_out = asyncio.run(scenario())
    finally:
        lock_conn.rollback()
        lock_conn.close()
    assert timed_out["isError"] is True
    assert _tool_error_code(timed_out) == EXPECTED_TIMEOUT_ERROR
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 2
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == EXPECTED_TIMEOUT_ERROR
    assert rows[0]["rerank_used"] is False
    assert rows[0]["degraded"] is False
    assert rows[0]["cost_usd"] == 0
    assert rows[0]["latency_ms"] >= 300
    assert rows[1]["status"] == "ok"
    assert table_count(seeded_database, "traces") == 0


def test_db_timeout_during_admission_returns_timeout_and_releases_slot(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    lock_conn = psycopg.connect(seeded_database)

    async def scenario() -> dict[str, Any]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            clock=fake_clock,
            max_concurrent_mcp=1,
            mcp_ip_hourly_quota=100,
            pipeline=pipeline_with_mcp(
                call_deadline_seconds=0.8,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=0.15,
            ),
        )
        async with app.router.lifespan_context(app):
            lock_conn.execute("LOCK TABLE mcp_calls IN ACCESS EXCLUSIVE MODE")
            try:
                async with async_mcp_client(app) as client:
                    timed_out = await call_tool_async(client, "list_documents", {}, request_id=1)
                    lock_conn.rollback()
                    after_timeout = await call_tool_async(client, "list_documents", {}, request_id=2)
                    assert after_timeout["isError"] is False
                    return timed_out
            finally:
                lock_conn.rollback()

    try:
        timed_out = asyncio.run(scenario())
    finally:
        lock_conn.rollback()
        lock_conn.close()
    assert timed_out["isError"] is True
    assert _tool_error_code(timed_out) == EXPECTED_TIMEOUT_ERROR
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"


def test_client_disconnect_cancels_tool_marks_cancelled_and_releases_slot(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    lock_conn = psycopg.connect(seeded_database)

    async def scenario() -> dict[str, Any]:
        app = make_mcp_app(
            seeded_database,
            auth_mode="none",
            clock=fake_clock,
            max_concurrent_mcp=1,
            mcp_ip_hourly_quota=100,
            pipeline=pipeline_with_mcp(
                call_deadline_seconds=5.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        async with app.router.lifespan_context(app):
            lock_conn.execute("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE")
            try:
                body = json.dumps(tools_call_body("list_documents", {})).encode("utf-8")
                disconnect_event = asyncio.Event()
                request_sent = False

                async def receive() -> dict[str, Any]:
                    nonlocal request_sent
                    if not request_sent:
                        request_sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    await disconnect_event.wait()
                    return {"type": "http.disconnect"}

                sent_messages: list[dict[str, Any]] = []

                async def send(message: dict[str, Any]) -> None:
                    sent_messages.append(message)

                headers = [
                    (key.lower().encode("latin-1"), value.encode("latin-1"))
                    for key, value in MCP_HEADERS.items()
                ]
                headers.extend(
                    [
                        (b"content-length", str(len(body)).encode("latin-1")),
                        (b"origin", b"http://127.0.0.1:8000"),
                    ]
                )
                scope = {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.3"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": "/mcp",
                    "raw_path": b"/mcp",
                    "query_string": b"",
                    "root_path": "",
                    "headers": headers,
                    "client": ("127.0.0.1", 50000),
                    "server": ("127.0.0.1", 8000),
                }
                request_task = asyncio.create_task(app(scope, receive, send))
                await _wait_until(lambda: _count_status(seeded_database, "running") == 1)
                disconnect_event.set()
                await asyncio.wait_for(request_task, timeout=3.0)
                await _wait_until(lambda: _count_status(seeded_database, "cancelled") == 1)
                lock_conn.rollback()
                async with async_mcp_client(app) as client:
                    next_call = await call_tool_async(client, "list_documents", {}, request_id=2)
                assert next_call["isError"] is False
                return next_call
            finally:
                lock_conn.rollback()

    try:
        next_call = asyncio.run(scenario())
    finally:
        lock_conn.rollback()
        lock_conn.close()
    assert next_call["isError"] is False
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 2
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["error_code"] == "cancelled"
    assert rows[1]["status"] == "ok"
    assert table_count(seeded_database, "traces") == 0


def test_orphan_running_calls_cleaned_at_startup_and_periodically(
    seeded_database: str,
    fake_clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("traffic_law_chatbot.api.app.BUDGET_CLEANUP_INTERVAL_SECONDS", 0.05)
    stale_created = fake_clock.now() - timedelta(hours=1)
    with psycopg.connect(seeded_database) as conn:
        conn.execute(
            """
            INSERT INTO mcp_calls (created_at, principal_kind, client_ip_hash, tool_name, status)
            VALUES (%s, 'ip', 'v1:stale-startup', 'list_documents', 'running'),
                   (%s, 'ip', 'v1:fresh', 'list_documents', 'running')
            """,
            (stale_created, fake_clock.now()),
        )
        conn.commit()

    app = make_mcp_app(seeded_database, auth_mode="none", clock=fake_clock)
    with sync_mcp_client(app) as client:
        assert client is not None
        rows = {row["client_ip_hash"]: row for row in mcp_call_rows(seeded_database)}
        assert rows["v1:stale-startup"]["status"] == "error"
        assert rows["v1:stale-startup"]["error_code"] == "orphan_timeout"
        assert rows["v1:stale-startup"]["latency_ms"] >= 3_600_000
        assert rows["v1:fresh"]["status"] == "running"

        with psycopg.connect(seeded_database) as conn:
            conn.execute(
                """
                INSERT INTO mcp_calls (created_at, principal_kind, client_ip_hash, tool_name, status)
                VALUES (%s, 'ip', 'v1:stale-periodic', 'list_documents', 'running')
                """,
                (stale_created,),
            )
            conn.commit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            rows = {row["client_ip_hash"]: row for row in mcp_call_rows(seeded_database)}
            if rows["v1:stale-periodic"]["status"] == "error":
                break
            time.sleep(0.05)
        assert rows["v1:stale-periodic"]["status"] == "error"
        assert rows["v1:stale-periodic"]["error_code"] == "orphan_timeout"
        assert rows["v1:fresh"]["status"] == "running"


def test_account_daily_quota_uses_vietnam_day_and_keeps_history_after_account_deletion(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    with psycopg.connect(test_database_url) as conn:
        account_id = int(
            conn.execute(
                """
                INSERT INTO accounts (email, password_hash)
                VALUES ('mcp-account@example.com', 'hash')
                RETURNING id
                """
            ).fetchone()[0]
        )
        conn.commit()

    settings = Settings(
        database_url=test_database_url,
        app_timezone="Asia/Ho_Chi_Minh",
        mcp_account_daily_quota=2,
    )
    pipeline = load_pipeline_config()
    principal = McpPrincipal.for_account(account_id=account_id, client_ip_hash="v1:account-ip")

    async def scenario(pool: Any) -> list[AdmissionRefusal]:
        repository = McpCallRepository(pool)
        admission = McpAdmission(
            settings=settings,
            pipeline=pipeline,
            call_repository=repository,
            limits=McpLimits(max_global=5),
            clock=fake_clock,
        )
        refusals: list[AdmissionRefusal] = []
        assert await admission.acquire_slot(principal)
        try:
            first = await admission.admit(principal, tool_name="list_documents")
            assert isinstance(first, AdmissionGrant)
            await admission.finalize_call(
                first.call_id,
                status="error",
                error_code="timeout",
                rerank_used=False,
                degraded=False,
                cost_usd=0.0,
                latency_ms=1,
            )
            second = await admission.admit(principal, tool_name="list_documents")
            assert isinstance(second, AdmissionGrant)
            third = await admission.admit(principal, tool_name="list_documents")
            assert isinstance(third, AdmissionRefusal)
            refusals.append(third)
        finally:
            admission.release_slot(principal)

        fake_clock.advance(hours=8)
        assert await admission.acquire_slot(principal)
        try:
            next_day = await admission.admit(principal, tool_name="list_documents")
            assert isinstance(next_day, AdmissionGrant)
        finally:
            admission.release_slot(principal)
        return refusals

    refusals = run_with_pool(test_database_url, scenario)
    assert [item.error_code for item in refusals] == ["rate_limited"]

    with psycopg.connect(test_database_url) as conn:
        rows_before = conn.execute(
            "SELECT principal_kind, account_id, client_ip_hash, status FROM mcp_calls ORDER BY id"
        ).fetchall()
        assert len(rows_before) == 3
        assert [row[3] for row in rows_before] == ["error", "running", "running"]
        conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
        conn.commit()
        rows_after = conn.execute(
            "SELECT principal_kind, account_id, client_ip_hash FROM mcp_calls ORDER BY id"
        ).fetchall()
    assert rows_after == [("account", None, "v1:account-ip")] * 3
