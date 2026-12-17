"""Jev rerank có kiểm soát và ngân sách mềm dùng chung cho `search_traffic_law` (T06)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from tests.mcp_support import (
    MCP_HEADERS,
    async_mcp_client,
    call_tool_async,
    call_tool_sync,
    make_mcp_app,
    mcp_call_rows,
    structured,
    sync_mcp_client,
    table_count,
    tools_call_body,
)
from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.corpus.integrity import load_dataset
from traffic_law_chatbot.corpus.loader import load_corpus
from traffic_law_chatbot.providers.ports import RerankCandidate, RerankResult
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

TOOL = "search_traffic_law"
DEFAULT_QUERY = "nồng độ cồn vượt quá 50 miligam trên 100 mililít máu"
TEST_KEY = "sk-or-v1-t06testkey0123456789abcdef"


KEY_PATH = "/api/admin/settings/openrouter-key"
SESSION_PATH = "/api/admin/session"
REGISTER_PATH = "/api/auth/register"
ADMIN_EMAIL = "quantri@example.com"
PASSWORD_VALUE = "matkhau123"
SETTINGS_KEY = "test-settings-key-t06"
X_REQUESTED_WITH = {"X-Requested-With": "XMLHttpRequest"}
GATE_URL = "https://openrouter.ai/api/alpha/decisions"
KEY_1 = "sk-or-v1-alphaAAAA1111t06xy"
KEY_2 = "sk-or-v1-betaBBBB2222t06mn"
MIDNIGHT_UTC = datetime(2026, 12, 6, 16, 59, 59, 500000, tzinfo=UTC)


@pytest.fixture(scope="module")
def corpus_database(test_database_url: str) -> str:
    corpus_dir = Settings().resolved_corpus_dir()
    assert load_dataset(corpus_dir).documents
    result = load_corpus(test_database_url, corpus_dir, force=True)
    assert result.status == "loaded"
    return test_database_url


@pytest.fixture(autouse=True)
def _clean_settings_table(test_database_url: str) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("TRUNCATE settings")
        conn.commit()


def rerank_pipeline(
    *,
    allow_rerank: bool = True,
    default_rerank: bool = True,
    reserve_usd: float = 0.005,
    **mcp_overrides: float,
) -> PipelineConfig:
    base = load_pipeline_config()
    return base.model_copy(
        update={
            "mcp": base.mcp.model_copy(
                update={
                    "allow_rerank": allow_rerank,
                    "default_rerank": default_rerank,
                    **mcp_overrides,
                }
            ),
            "budget": base.budget.model_copy(update={"mcp_rerank_reserve_usd": reserve_usd}),
        }
    )


def rerank_app(
    database_url: str,
    *,
    allow_rerank: bool = True,
    default_rerank: bool = True,
    key: str = TEST_KEY,
    pipeline: PipelineConfig | None = None,
    **overrides: Any,
) -> FastAPI:
    overrides.setdefault("embedding_client", FakeEmbeddingClient())
    return make_mcp_app(
        database_url,
        auth_mode="none",
        pipeline=pipeline or rerank_pipeline(allow_rerank=allow_rerank, default_rerank=default_rerank),
        openrouter_api_key=key,
        **overrides,
    )


def search(client, *, limit: int = 3, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"query": DEFAULT_QUERY, "limit": limit}
    if extra:
        arguments.update(extra)
    return call_tool_sync(client, TOOL, arguments)


def budget_state(database_url: str) -> tuple[object, Decimal, Decimal] | None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT day, spent_usd, reserved_usd FROM budget_days ORDER BY day DESC LIMIT 1"
        ).fetchone()
    return (row[0], row[1], row[2]) if row else None


class _ScoringDecision(FakeDecisionClient):
    """Chấm điểm tăng dần theo thứ tự ứng viên để đảo thứ hạng RRF có thể kiểm chứng."""

    def __init__(self, *, cost_usd: float = 0.002) -> None:
        super().__init__(rerank_cost_usd=cost_usd)
        self.seen: list[list[str]] = []

    async def rerank(
        self,
        question: str,
        candidates: Sequence[RerankCandidate],
        *,
        timeout_seconds: float | None = None,
    ) -> RerankResult:
        self.rerank_calls += 1
        self.seen.append([candidate.chunk_id for candidate in candidates])
        return RerankResult(
            scores=tuple(float(index) for index in range(len(candidates))),
            cost_usd=self.rerank_cost_usd,
        )


@pytest.mark.parametrize(
    ("allow_rerank", "default_rerank", "key", "expected_called"),
    [
        (False, True, TEST_KEY, False),
        (True, False, TEST_KEY, False),
        (True, True, "", False),
        (True, True, TEST_KEY, True),
    ],
)
def test_rerank_decision_table_requires_all_switches(
    corpus_database: str,
    allow_rerank: bool,
    default_rerank: bool,
    key: str,
    expected_called: bool,
) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = rerank_app(
        corpus_database,
        allow_rerank=allow_rerank,
        default_rerank=default_rerank,
        key=key,
        decision_client=decision,
    )
    with sync_mcp_client(app) as client:
        result = search(client, limit=2)

    assert result["isError"] is False
    payload = structured(result)
    assert decision.rerank_calls == (1 if expected_called else 0)
    assert payload["degraded"] is False
    assert payload["degraded_reasons"] == []
    rows = mcp_call_rows(corpus_database)
    assert len(rows) == 1
    assert rows[0]["rerank_used"] is expected_called
    assert rows[0]["degraded"] is False
    if expected_called:
        assert rows[0]["cost_usd"] == Decimal("0.001000")
        assert table_count(corpus_database, "budget_reservations") == 1
        state = budget_state(corpus_database)
        assert state is not None
        assert (state[1], state[2]) == (Decimal("0.001000"), Decimal("0.000000"))
    else:
        assert rows[0]["cost_usd"] == 0
        assert table_count(corpus_database, "budget_reservations") == 0


def test_search_tool_arguments_cannot_override_rerank_decision(corpus_database: str) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = rerank_app(corpus_database, allow_rerank=False, decision_client=decision)
    with sync_mcp_client(app) as client:
        result = search(
            client,
            limit=2,
            extra={"rerank": True, "allow_rerank": True, "default_rerank": True},
        )

    assert decision.rerank_calls == 0
    if not result["isError"]:
        assert structured(result)["degraded"] is False
        rows = mcp_call_rows(corpus_database)
        assert len(rows) == 1
        assert rows[0]["rerank_used"] is False
        assert table_count(corpus_database, "budget_reservations") == 0


def test_rerank_reorders_candidates_and_reconciles_call_and_budget(corpus_database: str) -> None:
    decision = _ScoringDecision(cost_usd=0.002)
    app = rerank_app(corpus_database, decision_client=decision)
    with sync_mcp_client(app) as client:
        result = search(client, limit=3)

    assert result["isError"] is False
    payload = structured(result)
    assert payload["degraded"] is False
    assert payload["degraded_reasons"] == []
    evidence = payload["evidence"]
    assert evidence
    seen = decision.seen[0]
    assert len(seen) > 1
    # Điểm cao nhất thuộc ứng viên cuối RRF; Bước cấu trúc giữ thứ tự rerank làm gốc.
    assert evidence[0]["chunk_id"] == seen[-1]

    rows = mcp_call_rows(corpus_database)
    assert len(rows) == 1
    assert rows[0]["status"] == "ok"
    assert rows[0]["rerank_used"] is True
    assert rows[0]["degraded"] is False
    assert rows[0]["cost_usd"] == Decimal("0.002000")
    state = budget_state(corpus_database)
    assert state is not None
    assert (state[1], state[2]) == (Decimal("0.002000"), Decimal("0.000000"))
    with psycopg.connect(corpus_database) as conn:
        reservation = conn.execute(
            "SELECT trace_id, mcp_call_id, actual_usd, settled_at FROM budget_reservations"
        ).fetchone()
    assert reservation is not None
    assert reservation[0] is None
    assert reservation[1] == rows[0]["id"]
    assert reservation[2] == Decimal("0.002000")
    assert reservation[3] is not None
    assert table_count(corpus_database, "traces") == 0


def _decision_answer(request: httpx.Request) -> httpx.Response:
    payload = json.loads(request.content)
    answers = {key: {"type": "score", "score": 1.0} for key in payload["questions"]}
    return httpx.Response(200, json={"answers": answers, "usage": {"cost": 0.001}})


def _admin_login(client: TestClient, database_url: str) -> None:
    response = client.post(REGISTER_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    with psycopg.connect(database_url) as conn:
        conn.execute("UPDATE accounts SET role = 'super_admin' WHERE email = %s", (ADMIN_EMAIL,))
        conn.commit()
    client.cookies.clear()
    response = client.post(SESSION_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text


def _put_key(client: TestClient, key: str) -> None:
    response = client.put(KEY_PATH, json={"key": key}, headers=X_REQUESTED_WITH)
    assert response.status_code == 200, response.text


def test_rerank_hot_rotates_openrouter_key_from_admin_settings(
    corpus_database: str,
    fake_clock: FakeClock,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
) -> None:
    settings = Settings(
        database_url=corpus_database,
        mcp_auth_mode="none",
        openrouter_api_key="",
        settings_key=SETTINGS_KEY,
    )
    app = create_app(
        settings=settings,
        pipeline=rerank_pipeline(),
        clock=fake_clock,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        embedding_client=FakeEmbeddingClient(),
        decision_client=None,
        llm_client=FakeLLMClient(error=AssertionError("không được gọi LLM")),
    )
    with respx.mock(assert_all_called=False) as router:
        route = router.post(GATE_URL).mock(side_effect=_decision_answer)
        with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as client:
            _admin_login(client, corpus_database)
            before = search(client, limit=2)
            assert before["isError"] is False
            assert structured(before)["degraded"] is False
            assert route.call_count == 0
            assert mcp_call_rows(corpus_database)[0]["rerank_used"] is False

            _put_key(client, KEY_1)
            first = search(client, limit=2)
            assert first["isError"] is False
            assert structured(first)["degraded"] is False
            assert route.call_count >= 1
            first_calls = route.calls[:]
            assert first_calls[0].request.headers["authorization"] == f"Bearer {KEY_1}"

            _put_key(client, KEY_2)
            count_before = route.call_count
            second = search(client, limit=2)
            assert second["isError"] is False
            assert structured(second)["degraded"] is False
            assert route.call_count > count_before
            assert route.calls[count_before].request.headers["authorization"] == f"Bearer {KEY_2}"

    rows = mcp_call_rows(corpus_database)
    assert [row["rerank_used"] for row in rows] == [False, True, True]
    assert all(row["degraded"] is False for row in rows)
    assert rows[1]["cost_usd"] > 0
    assert rows[2]["cost_usd"] > 0
    state = budget_state(corpus_database)
    assert state is not None
    assert state[1] == rows[1]["cost_usd"] + rows[2]["cost_usd"]
    assert state[2] == 0


def test_breaker_open_skips_reserve_and_keeps_rrf_degraded(
    corpus_database: str,
    fake_clock: FakeClock,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
) -> None:
    settings = Settings(
        database_url=corpus_database,
        mcp_auth_mode="none",
        openrouter_api_key=KEY_1,
        settings_key=SETTINGS_KEY,
    )
    app = create_app(
        settings=settings,
        pipeline=rerank_pipeline(reserve_usd=0.005),
        clock=fake_clock,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        embedding_client=FakeEmbeddingClient(),
        decision_client=None,
        llm_client=FakeLLMClient(error=AssertionError("không được gọi LLM")),
    )
    with respx.mock(assert_all_called=False) as router:
        route = router.post(GATE_URL).mock(return_value=httpx.Response(503, json={"error": "down"}))
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            first = search(client, limit=2)
            assert first["isError"] is False
            first_payload = structured(first)
            assert first_payload["degraded"] is True
            assert first_payload["degraded_reasons"] == ["rerank_khong_kha_dung"]
            assert first_payload["evidence"]
            assert route.call_count == 1

            second = search(client, limit=2)
            assert second["isError"] is False
            second_payload = structured(second)
            assert second_payload["degraded"] is True
            assert second_payload["degraded_reasons"] == ["rerank_khong_kha_dung"]
            assert second_payload["evidence"]
            # Breaker đang mở: không gọi Jev, không đặt giữ ngân sách.
            assert route.call_count == 1

    rows = mcp_call_rows(corpus_database)
    assert [row["status"] for row in rows] == ["ok", "ok"]
    assert rows[0]["rerank_used"] is True
    assert rows[0]["degraded"] is True
    assert rows[0]["cost_usd"] == Decimal("0.005000")
    assert rows[1]["rerank_used"] is False
    assert rows[1]["degraded"] is True
    assert rows[1]["cost_usd"] == 0
    assert table_count(corpus_database, "budget_reservations") == 1
    state = budget_state(corpus_database)
    assert state is not None
    assert (state[1], state[2]) == (Decimal("0.005000"), Decimal("0.000000"))


def test_budget_exhausted_keeps_rrf_degraded_without_calling_decision(corpus_database: str) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = rerank_app(
        corpus_database,
        decision_client=decision,
        daily_budget_usd=0.001,
        mcp_daily_budget_usd=0.001,
        pipeline=rerank_pipeline(reserve_usd=0.005),
    )
    with sync_mcp_client(app) as client:
        result = search(client, limit=2)

    assert result["isError"] is False
    payload = structured(result)
    assert payload["degraded"] is True
    assert payload["degraded_reasons"] == ["rerank_khong_kha_dung"]
    assert payload["evidence"]
    assert decision.rerank_calls == 0
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "ok"
    assert rows[0]["rerank_used"] is False
    assert rows[0]["degraded"] is True
    assert rows[0]["cost_usd"] == 0
    assert table_count(corpus_database, "budget_reservations") == 0
    assert budget_state(corpus_database) is None


def test_mcp_secondary_cap_leaves_chat_budget_available(corpus_database: str) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.004)
    app = rerank_app(
        corpus_database,
        decision_client=decision,
        daily_budget_usd=1.0,
        mcp_daily_budget_usd=0.005,
        pipeline=rerank_pipeline(reserve_usd=0.005),
    )
    with sync_mcp_client(app) as client:
        first = search(client, limit=2)
        second = search(client, limit=2)

    assert structured(first)["degraded"] is False
    assert structured(second)["degraded"] is True
    assert structured(second)["degraded_reasons"] == ["rerank_khong_kha_dung"]
    assert decision.rerank_calls == 1
    rows = mcp_call_rows(corpus_database)
    assert [row["rerank_used"] for row in rows] == [True, False]
    assert [row["cost_usd"] for row in rows] == [Decimal("0.004000"), 0]
    assert table_count(corpus_database, "budget_reservations") == 1
    state = budget_state(corpus_database)
    assert state is not None
    assert (state[1], state[2]) == (Decimal("0.004000"), Decimal("0.000000"))


def test_dense_and_jev_failures_report_all_degraded_reasons(corpus_database: str) -> None:
    decision = FakeDecisionClient(rerank_error=RuntimeError("jev down"))
    app = rerank_app(
        corpus_database,
        decision_client=decision,
        embedding_client=FakeEmbeddingClient(error=RuntimeError("embedding down")),
    )
    with sync_mcp_client(app) as client:
        result = search(client, limit=2)

    assert result["isError"] is False
    payload = structured(result)
    assert payload["degraded"] is True
    assert payload["degraded_reasons"] == ["dense_khong_kha_dung", "rerank_khong_kha_dung"]
    assert payload["evidence"]
    assert decision.rerank_calls == 1
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "ok"
    assert rows[0]["rerank_used"] is True
    assert rows[0]["degraded"] is True
    assert rows[0]["cost_usd"] == Decimal("0.005000")
    assert table_count(corpus_database, "budget_reservations") == 1


def _count_status(database_url: str, status: str) -> int:
    with psycopg.connect(database_url) as conn:
        return int(conn.execute("SELECT count(*) FROM mcp_calls WHERE status = %s", (status,)).fetchone()[0])


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await asyncio.to_thread(predicate):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("quá hạn chờ điều kiện kiểm thử")


def _raw_mcp_task(app: FastAPI, *, arguments: dict[str, Any], disconnect_event: asyncio.Event) -> asyncio.Task:
    body = json.dumps(tools_call_body(TOOL, arguments)).encode("utf-8")
    headers = [(key.lower().encode("latin-1"), value.encode("latin-1")) for key, value in MCP_HEADERS.items()]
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
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(_message: dict[str, Any]) -> None:
        return None

    return asyncio.create_task(app(scope, receive, send))


def _budget_rows(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return list(conn.execute("SELECT day, spent_usd, reserved_usd FROM budget_days ORDER BY day").fetchall())


def _reservation_rows(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return list(
            conn.execute(
                "SELECT trace_id, mcp_call_id, day, amount_usd, actual_usd, settled_at "
                "FROM budget_reservations ORDER BY id"
            ).fetchall()
        )


def test_timeout_before_jev_send_across_midnight_leaves_no_reservation(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    fake_clock.set(MIDNIGHT_UTC)
    decision = FakeDecisionClient(rerank_cost_usd=0.002)

    async def scenario() -> dict[str, Any]:
        app = rerank_app(
            corpus_database,
            clock=fake_clock,
            decision_client=decision,
            embedding_client=FakeEmbeddingClient(delay_seconds=2.0),
            pipeline=rerank_pipeline(
                call_deadline_seconds=0.25,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        async with app.router.lifespan_context(app), async_mcp_client(app) as client:
            task = asyncio.create_task(call_tool_async(client, TOOL, {"query": DEFAULT_QUERY, "limit": 2}))
            await _wait_until(lambda: _count_status(corpus_database, "running") == 1)
            fake_clock.advance(seconds=1)
            return await asyncio.wait_for(task, timeout=3.0)

    result = asyncio.run(scenario())
    assert result["isError"] is True
    assert structured(result)["error_code"] == "timeout"
    assert decision.rerank_calls == 0
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "timeout"
    assert rows[0]["rerank_used"] is False
    assert rows[0]["degraded"] is False
    assert rows[0]["cost_usd"] == 0
    assert _reservation_rows(corpus_database) == []
    assert _budget_rows(corpus_database) == []


def test_timeout_after_jev_send_across_midnight_settles_on_original_day(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    fake_clock.set(MIDNIGHT_UTC)
    decision = FakeDecisionClient(delay_seconds=2.0, rerank_cost_usd=0.002)

    async def scenario() -> dict[str, Any]:
        app = rerank_app(
            corpus_database,
            clock=fake_clock,
            decision_client=decision,
            pipeline=rerank_pipeline(
                call_deadline_seconds=1.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        async with app.router.lifespan_context(app), async_mcp_client(app) as client:
            task = asyncio.create_task(call_tool_async(client, TOOL, {"query": DEFAULT_QUERY, "limit": 2}))
            await _wait_until(lambda: table_count(corpus_database, "budget_reservations") == 1)
            fake_clock.advance(seconds=1)
            return await asyncio.wait_for(task, timeout=3.0)

    result = asyncio.run(scenario())
    assert result["isError"] is True
    assert structured(result)["error_code"] == "timeout"
    assert decision.rerank_calls == 1
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "timeout"
    assert rows[0]["rerank_used"] is True
    assert rows[0]["degraded"] is True
    assert rows[0]["cost_usd"] == Decimal("0.005000")
    reservations = _reservation_rows(corpus_database)
    assert len(reservations) == 1
    assert reservations[0][0] is None
    assert reservations[0][1] == rows[0]["id"]
    assert reservations[0][2] == date(2026, 12, 6)
    assert reservations[0][3] == Decimal("0.005000")
    assert reservations[0][4] == Decimal("0.005000")
    assert reservations[0][5] is not None
    assert _budget_rows(corpus_database) == [(date(2026, 12, 6), Decimal("0.005000"), Decimal("0.000000"))]


def test_cancel_after_jev_send_across_midnight_settles_on_original_day(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    fake_clock.set(MIDNIGHT_UTC)
    decision = FakeDecisionClient(delay_seconds=2.0, rerank_cost_usd=0.002)

    async def scenario() -> None:
        app = rerank_app(
            corpus_database,
            clock=fake_clock,
            decision_client=decision,
            pipeline=rerank_pipeline(
                call_deadline_seconds=5.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        disconnect_event = asyncio.Event()
        async with app.router.lifespan_context(app):
            task = _raw_mcp_task(
                app,
                arguments={"query": DEFAULT_QUERY, "limit": 2},
                disconnect_event=disconnect_event,
            )
            await _wait_until(lambda: table_count(corpus_database, "budget_reservations") == 1)
            fake_clock.advance(seconds=1)
            disconnect_event.set()
            await asyncio.wait_for(task, timeout=3.0)
            await _wait_until(lambda: _count_status(corpus_database, "cancelled") == 1)

    asyncio.run(scenario())
    assert decision.rerank_calls == 1
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["error_code"] == "cancelled"
    assert rows[0]["rerank_used"] is True
    assert rows[0]["degraded"] is True
    assert rows[0]["cost_usd"] == Decimal("0.005000")
    reservations = _reservation_rows(corpus_database)
    assert len(reservations) == 1
    assert reservations[0][1] == rows[0]["id"]
    assert reservations[0][2] == date(2026, 12, 6)
    assert reservations[0][4] == Decimal("0.005000")
    assert reservations[0][5] is not None
    assert _budget_rows(corpus_database) == [(date(2026, 12, 6), Decimal("0.005000"), Decimal("0.000000"))]


def test_cancel_before_jev_send_across_midnight_leaves_no_reservation(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    fake_clock.set(MIDNIGHT_UTC)
    decision = FakeDecisionClient(rerank_cost_usd=0.002)

    async def scenario() -> None:
        app = rerank_app(
            corpus_database,
            clock=fake_clock,
            decision_client=decision,
            embedding_client=FakeEmbeddingClient(delay_seconds=2.0),
            pipeline=rerank_pipeline(
                call_deadline_seconds=5.0,
                slot_timeout_seconds=0.05,
                db_timeout_seconds=2.0,
            ),
        )
        disconnect_event = asyncio.Event()
        async with app.router.lifespan_context(app):
            task = _raw_mcp_task(
                app,
                arguments={"query": DEFAULT_QUERY, "limit": 2},
                disconnect_event=disconnect_event,
            )
            await _wait_until(lambda: _count_status(corpus_database, "running") == 1)
            fake_clock.advance(seconds=1)
            disconnect_event.set()
            await asyncio.wait_for(task, timeout=3.0)
            await _wait_until(lambda: _count_status(corpus_database, "cancelled") == 1)

    asyncio.run(scenario())
    assert decision.rerank_calls == 0
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["error_code"] == "cancelled"
    assert rows[0]["rerank_used"] is False
    assert rows[0]["degraded"] is False
    assert rows[0]["cost_usd"] == 0
    assert _reservation_rows(corpus_database) == []
    assert _budget_rows(corpus_database) == []


def _lock_waiters(database_url: str) -> int:
    with psycopg.connect(database_url) as conn:
        return int(
            conn.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' "
                "AND query ILIKE '%budget_days%'"
            ).fetchone()[0]
        )


def test_mcp_and_chat_race_for_last_budget_slot_keeps_one_owner(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    day = date(2026, 12, 6)
    lock_conn = psycopg.connect(corpus_database, autocommit=True)
    lock_conn.execute("INSERT INTO budget_days (day) VALUES (%s) ON CONFLICT DO NOTHING", (day,))
    lock_conn.execute("BEGIN")
    lock_conn.execute("SELECT 1 FROM budget_days WHERE day = %s FOR UPDATE", (day,))
    decision = FakeDecisionClient(rerank_cost_usd=0.005)

    async def scenario() -> tuple[httpx.Response, dict[str, Any]]:
        app = make_mcp_app(
            corpus_database,
            auth_mode="none",
            clock=fake_clock,
            pipeline=rerank_pipeline(reserve_usd=0.005),
            embedding_client=FakeEmbeddingClient(),
            decision_client=decision,
            llm_client=FakeLLMClient(),
            openrouter_api_key=TEST_KEY,
            daily_budget_usd=0.005,
            mcp_daily_budget_usd=0.005,
        )
        async with app.router.lifespan_context(app), async_mcp_client(app) as client:
            chat_task = asyncio.create_task(
                client.post(
                    "/api/chat",
                    json={"question": "Mức phạt nồng độ cồn với xe máy là bao nhiêu?"},
                    headers={"Origin": "http://localhost:5173"},
                )
            )
            mcp_task = asyncio.create_task(
                call_tool_async(client, TOOL, {"query": DEFAULT_QUERY, "limit": 2})
            )
            try:
                await _wait_until(lambda: _lock_waiters(corpus_database) >= 2)
            finally:
                lock_conn.execute("ROLLBACK")
            return await asyncio.wait_for(asyncio.gather(chat_task, mcp_task), timeout=10.0)

    try:
        chat_response, mcp_result = asyncio.run(scenario())
    finally:
        with contextlib.suppress(Exception):
            lock_conn.execute("ROLLBACK")
        lock_conn.close()

    assert chat_response.status_code == 200, chat_response.text
    assert mcp_result["isError"] is False
    rows = mcp_call_rows(corpus_database)
    assert len(rows) == 1
    reservations = _reservation_rows(corpus_database)
    assert len(reservations) == 1
    state = budget_state(corpus_database)
    assert state is not None
    assert state[2] == Decimal("0.000000")
    assert table_count(corpus_database, "traces") == 1

    if reservations[0][1] is not None:
        # MCP thắng lượt đặt giữ cuối: chat nhận budget refusal, MCP rerank bình thường.
        assert reservations[0][0] is None
        assert reservations[0][1] == rows[0]["id"]
        assert rows[0]["rerank_used"] is True
        assert structured(mcp_result)["degraded"] is False
        assert "vuot_ngan_sach" in chat_response.text
    else:
        # Chat thắng: MCP không đặt giữ được nên giữ RRF và báo suy giảm.
        assert reservations[0][0] is not None
        assert rows[0]["rerank_used"] is False
        assert rows[0]["degraded"] is True
        assert rows[0]["cost_usd"] == 0
        assert structured(mcp_result)["degraded"] is True
        assert structured(mcp_result)["degraded_reasons"] == ["rerank_khong_kha_dung"]
        assert "vuot_ngan_sach" not in chat_response.text


def test_mcp_owned_orphan_reservation_and_call_cleaned_at_startup(
    corpus_database: str, fake_clock: FakeClock
) -> None:
    old = fake_clock.now() - timedelta(days=1)
    day = date(2026, 12, 6)
    with psycopg.connect(corpus_database) as conn:
        call_id = conn.execute(
            """
            INSERT INTO mcp_calls (created_at, principal_kind, client_ip_hash, tool_name, status)
            VALUES (%s, 'ip', 'deadbeef', 'search_traffic_law', 'running')
            RETURNING id
            """,
            (old,),
        ).fetchone()[0]
        conn.execute("INSERT INTO budget_days (day, spent_usd, reserved_usd) VALUES (%s, 0, 0.005)", (day,))
        conn.execute(
            "INSERT INTO budget_reservations (mcp_call_id, day, amount_usd, created_at) VALUES (%s, %s, 0.005, %s)",
            (call_id, day, old),
        )
        conn.commit()

    app = rerank_app(corpus_database, clock=fake_clock)
    with sync_mcp_client(app):
        pass

    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "error"
    assert rows[0]["error_code"] == "orphan_timeout"
    reservations = _reservation_rows(corpus_database)
    assert len(reservations) == 1
    assert reservations[0][1] == call_id
    assert reservations[0][4] is None
    assert reservations[0][5] is not None
    assert _budget_rows(corpus_database) == [(day, Decimal("0.000000"), Decimal("0.000000"))]


def test_rerank_unknown_cost_keeps_reserve_as_actual(corpus_database: str) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001, rerank_cost_unknown=True)
    app = rerank_app(
        corpus_database,
        decision_client=decision,
        pipeline=rerank_pipeline(reserve_usd=0.005),
    )
    with sync_mcp_client(app) as client:
        result = search(client, limit=2)

    assert result["isError"] is False
    payload = structured(result)
    assert payload["degraded"] is False
    rows = mcp_call_rows(corpus_database)
    assert rows[0]["status"] == "ok"
    assert rows[0]["rerank_used"] is True
    assert rows[0]["cost_usd"] == Decimal("0.005000")
    state = budget_state(corpus_database)
    assert state is not None
    assert (state[1], state[2]) == (Decimal("0.005000"), Decimal("0.000000"))
