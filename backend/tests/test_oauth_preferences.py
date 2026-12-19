"""Hợp đồng Chặng 2 T12: công tắc Jev rerank MCP theo tài khoản và cổng quyết định OAuth."""

from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient
from tests.mcp_support import mcp_call_rows, structured, table_count, tools_call_body
from tests.oauth_support import (
    OAUTH_TEST_ORIGIN,
    issue_oauth_tokens,
    login_oauth_account,
    make_oauth_app,
    oauth_http_client,
    oauth_mcp_post,
    register_oauth_client,
)
from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config

PREFERENCES_PATH = "/oauth/account/preferences"
SEARCH_TOOL = "search_traffic_law"
SEARCH_ARGUMENTS = {
    "query": "nồng độ cồn vượt quá 50 miligam trên 100 mililít máu",
    "limit": 2,
}
OPENROUTER_KEY = "sk-or-v1-t12-testkey0123456789abcdef"


def _flags(database_url: str) -> dict[str, bool]:
    with psycopg.connect(database_url) as conn:
        rows = conn.execute("SELECT email, mcp_rerank_enabled FROM accounts ORDER BY email").fetchall()
    return {email: bool(flag) for email, flag in rows}


def _patch(client: TestClient, value: object, *, headers: dict[str, str] | None = None):
    return client.patch(
        PREFERENCES_PATH,
        json={"mcp_rerank_enabled": value},
        headers={"Origin": OAUTH_TEST_ORIGIN} if headers is None else headers,
    )


def _search(client: TestClient, access_token: str):
    return oauth_mcp_post(client, access_token, tools_call_body(SEARCH_TOOL, SEARCH_ARGUMENTS))


def _oauth_pipeline(*, allow_rerank: bool, default_rerank: bool) -> PipelineConfig:
    base = load_pipeline_config()
    return base.model_copy(
        update={
            "mcp": base.mcp.model_copy(
                update={"allow_rerank": allow_rerank, "default_rerank": default_rerank}
            ),
        }
    )


def test_preferences_cookie_contract_two_accounts_origin_and_bearer_rejection(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        assert client.get(PREFERENCES_PATH).status_code == 401
        assert client.get(PREFERENCES_PATH, headers={"Origin": "https://evil.example"}).status_code == 403

        client_id = register_oauth_client(client)
        login_oauth_account(client, email="first@example.com")
        tokens = issue_oauth_tokens(client, client_id=client_id, state="state-preferences")

        default_get = client.get(PREFERENCES_PATH)
        assert default_get.status_code == 200, default_get.text
        assert default_get.headers["cache-control"] == "no-store"
        assert default_get.headers["referrer-policy"] == "no-referrer"
        assert default_get.json() == {"mcp_rerank_enabled": False, "rerank_available": False}
        assert _flags(test_database_url) == {"first@example.com": False}

        assert client.get(PREFERENCES_PATH, headers={"Origin": "https://evil.example"}).status_code == 403
        assert _patch(client, True, headers={}).status_code == 403
        assert _patch(client, True, headers={"Origin": "https://evil.example"}).status_code == 403
        for invalid in ("true", 1, None):
            assert _patch(client, invalid).status_code == 422
        extra_field = client.patch(
            PREFERENCES_PATH,
            json={"mcp_rerank_enabled": True, "extra": True},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert extra_field.status_code == 422
        assert _flags(test_database_url) == {"first@example.com": False}

        updated = _patch(client, True)
        assert updated.status_code == 200, updated.text
        assert updated.json() == {"mcp_rerank_enabled": True, "rerank_available": False}
        assert _flags(test_database_url) == {"first@example.com": True}

        # Bearer MCP (kể cả token hợp lệ) không được thay thế hay bổ sung phiên cookie ở API này.
        bearer_patch = client.patch(
            PREFERENCES_PATH,
            json={"mcp_rerank_enabled": False},
            headers={"Authorization": f"Bearer {tokens.access_token}", "Origin": OAUTH_TEST_ORIGIN},
        )
        assert bearer_patch.status_code in {401, 403}
        bearer_get = client.get(PREFERENCES_PATH, headers={"Authorization": f"Bearer {tokens.access_token}"})
        assert bearer_get.status_code in {401, 403}
        assert _flags(test_database_url) == {"first@example.com": True}

        login_oauth_account(client, email="second@example.com")
        assert client.get(PREFERENCES_PATH).json() == {"mcp_rerank_enabled": False, "rerank_available": False}
        assert _patch(client, False).json() == {"mcp_rerank_enabled": False, "rerank_available": False}
        assert _flags(test_database_url) == {"first@example.com": True, "second@example.com": False}
        assert _patch(client, True).json() == {"mcp_rerank_enabled": True, "rerank_available": False}
        assert _flags(test_database_url) == {"first@example.com": True, "second@example.com": True}

        login_oauth_account(client, email="first@example.com", register=False)
        assert client.get(PREFERENCES_PATH).json() == {"mcp_rerank_enabled": True, "rerank_available": False}


def test_preferences_endpoints_are_not_mounted_outside_oauth_mode(test_database_url: str) -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            database_url=test_database_url,
            bootstrap_super_admin_email="",
            bootstrap_super_admin_password="",
            mcp_auth_mode="disabled",
        )
    )
    with TestClient(app) as client:
        assert client.get(PREFERENCES_PATH).status_code == 404
        assert client.patch(PREFERENCES_PATH, json={"mcp_rerank_enabled": True}).status_code == 404


@pytest.mark.parametrize(
    ("allow_rerank", "key", "expected_calls"),
    [
        (False, OPENROUTER_KEY, 0),
        (True, "", 0),
        (True, OPENROUTER_KEY, 1),
    ],
)
def test_oauth_rerank_requires_global_allow_effective_key_and_account_flag(
    seeded_database: str,
    fake_clock: FakeClock,
    allow_rerank: bool,
    key: str,
    expected_calls: int,
) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = make_oauth_app(
        seeded_database,
        clock=fake_clock,
        pipeline=_oauth_pipeline(allow_rerank=allow_rerank, default_rerank=False),
        embedding_client=FakeEmbeddingClient(),
        decision_client=decision,
        openrouter_api_key=key,
    )
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="rerank-gate@example.com")
        tokens = issue_oauth_tokens(client, client_id=client_id, state="state-gate")
        updated = _patch(client, True)
        assert updated.status_code == 200
        assert updated.json() == {"mcp_rerank_enabled": True, "rerank_available": bool(expected_calls)}
        assert client.get(PREFERENCES_PATH).json() == updated.json()
        response = _search(client, tokens.access_token)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False
    assert decision.rerank_calls == expected_calls
    rows = mcp_call_rows(seeded_database)
    assert len(rows) == 1
    assert rows[0]["rerank_used"] is (expected_calls == 1)
    assert table_count(seeded_database, "budget_reservations") == expected_calls
    assert structured(result)["degraded"] is False


def test_account_preference_toggle_takes_effect_immediately_and_stays_per_account(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = make_oauth_app(
        seeded_database,
        clock=fake_clock,
        pipeline=_oauth_pipeline(allow_rerank=True, default_rerank=True),
        embedding_client=FakeEmbeddingClient(),
        decision_client=decision,
        openrouter_api_key=OPENROUTER_KEY,
    )
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="first@example.com")
        first_tokens = issue_oauth_tokens(client, client_id=client_id, state="state-first")
        first_search = _search(client, first_tokens.access_token)
        assert first_search.json()["result"]["isError"] is False
        assert decision.rerank_calls == 0
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is False

        assert _patch(client, True).status_code == 200
        after_enable = _search(client, first_tokens.access_token)
        assert after_enable.json()["result"]["isError"] is False
        assert decision.rerank_calls == 1
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is True

        login_oauth_account(client, email="second@example.com")
        second_tokens = issue_oauth_tokens(client, client_id=client_id, state="state-second")
        assert client.get(PREFERENCES_PATH).json() == {"mcp_rerank_enabled": False, "rerank_available": True}
        second_search = _search(client, second_tokens.access_token)
        assert second_search.json()["result"]["isError"] is False
        assert decision.rerank_calls == 1
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is False

        assert _patch(client, True).status_code == 200
        second_after_enable = _search(client, second_tokens.access_token)
        assert second_after_enable.json()["result"]["isError"] is False
        assert decision.rerank_calls == 2
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is True

        login_oauth_account(client, email="first@example.com", register=False)
        assert _patch(client, False).status_code == 200
        after_disable = _search(client, first_tokens.access_token)
        assert after_disable.json()["result"]["isError"] is False
        assert decision.rerank_calls == 2
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is False

        second_still_enabled = _search(client, second_tokens.access_token)
        assert second_still_enabled.json()["result"]["isError"] is False
        assert decision.rerank_calls == 3
        assert mcp_call_rows(seeded_database)[-1]["rerank_used"] is True
        assert _flags(seeded_database) == {"first@example.com": False, "second@example.com": True}
