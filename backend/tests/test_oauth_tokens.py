"""Hợp đồng Chặng 2 T10: đổi code PKCE, xoay refresh chống replay, kiểm token MCP và hạn mức tài khoản."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient
from tests.mcp_support import INITIALIZE_BODY, mcp_call_rows, structured, table_count, tools_call_body
from tests.oauth_support import (
    DEFAULT_CLIENT_REDIRECT_URI,
    OAUTH_FORM_HEADERS,
    OAUTH_ISSUER,
    OAUTH_RESOURCE,
    OAUTH_RESOURCE_METADATA_URL,
    exchange_authorization_code,
    issue_authorization_code,
    issue_oauth_tokens,
    login_oauth_account,
    make_oauth_app,
    oauth_code_rows,
    oauth_grant_rows,
    oauth_http_client,
    oauth_mcp_headers,
    oauth_mcp_post,
    oauth_token_rows,
    parse_token_pair,
    post_token_form,
    refresh_oauth_token,
    register_oauth_client,
)
from tests.support import FakeClock
from traffic_law_chatbot.api import app as app_module
from traffic_law_chatbot.config import load_pipeline_config
from traffic_law_chatbot.oauth.consent import OAUTH_CODE_TTL
from traffic_law_chatbot.oauth.tokens import OAUTH_ACCESS_TTL

EXPECTED_CHALLENGE = f'Bearer resource_metadata="{OAUTH_RESOURCE_METADATA_URL}"'
EXPECTED_ACCESS_EXPIRES_IN = int(OAUTH_ACCESS_TTL.total_seconds())


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _token_grant_id(database_url: str, access_token: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT grant_id FROM oauth_tokens WHERE access_token_hash = %s",
            (_hash(access_token),),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _mcp_initialize(client: TestClient, access_token: str | None) -> httpx.Response:
    return client.post("/mcp", headers=oauth_mcp_headers(access_token), json=INITIALIZE_BODY)


def test_token_limit_is_shared_by_grant_types_per_ip_and_expires(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        for _ in range(120):
            assert client.post("/oauth/token", data={"grant_type": "authorization_code"}).status_code == 400
        refresh = {"grant_type": "refresh_token"}
        limited = client.post("/oauth/token", data=refresh)
        assert limited.status_code == 429
        assert limited.json()["error"] == "rate_limited"
        assert "no-store" in limited.headers["cache-control"]
        other = client.post("/oauth/token", data=refresh, headers={"X-Real-IP": "203.0.113.50"})
        assert other.status_code == 400
        fake_clock.advance(seconds=61)
        assert client.post("/oauth/token", data=refresh).status_code == 400


def test_code_exchange_issues_hashed_pair_and_oauth_bearer_calls_mcp_tool(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(seeded_database, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-token@example.com")
        flow = issue_authorization_code(client, client_id=client_id, state="state-exchange")

        response = post_token_form(
            client,
            {
                "grant_type": "authorization_code",
                "code": flow.code,
                "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": flow.code_verifier,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["referrer-policy"] == "no-referrer"
        payload = response.json()
        assert payload["token_type"] == "Bearer"
        assert payload["expires_in"] == EXPECTED_ACCESS_EXPIRES_IN
        assert payload["scope"] == "mcp:read"
        pair = parse_token_pair(response)

        tokens = oauth_token_rows(seeded_database)
        assert len(tokens) == 1
        token_row = tokens[0]
        grant = oauth_grant_rows(seeded_database)[0]
        assert token_row["grant_id"] == grant["id"]
        assert token_row["access_token_hash"] == _hash(pair.access_token)
        assert token_row["refresh_token_hash"] == _hash(pair.refresh_token)
        assert pair.access_token not in {token_row["access_token_hash"], token_row["refresh_token_hash"]}
        assert pair.refresh_token not in {token_row["access_token_hash"], token_row["refresh_token_hash"]}
        assert token_row["access_expires_at"] == fake_clock.now() + OAUTH_ACCESS_TTL
        assert token_row["used_at"] is None
        assert token_row["revoked_at"] is None
        assert oauth_code_rows(seeded_database)[0]["used_at"] == fake_clock.now()
        assert grant["last_used_at"] == fake_clock.now()

        fake_clock.advance(seconds=59)
        initialized = _mcp_initialize(client, pair.access_token)
        assert initialized.status_code == 200, initialized.text
        assert oauth_grant_rows(seeded_database)[0]["last_used_at"] == grant["last_used_at"]
        fake_clock.advance(seconds=1)
        called = oauth_mcp_post(client, pair.access_token, tools_call_body("list_documents", {}))
        assert called.status_code == 200, called.text
        assert oauth_grant_rows(seeded_database)[0]["last_used_at"] == fake_clock.now()
        result = called.json()["result"]
        assert result["isError"] is False
        assert structured(result)["documents"]
        calls = mcp_call_rows(seeded_database)
        assert len(calls) == 1
        assert calls[0]["principal_kind"] == "account"
        assert calls[0]["account_id"] == grant["account_id"]
        assert calls[0]["status"] == "ok"


def test_code_exchange_rejects_bad_verifier_client_callback_resource_scope_expiry_and_reuse(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        other_client_id = register_oauth_client(client, redirect_uris=("https://other.example/callback",))
        login_oauth_account(client, email="oauth-bad-code@example.com")

        wrong_cases: list[tuple[dict[str, str], str]] = [
            ({"code_verifier": "a" * 43}, "invalid_grant"),
            ({"redirect_uri": "https://client.example/callback/khac"}, "invalid_grant"),
            ({"client_id": other_client_id}, "invalid_grant"),
            ({"client_id": "unknown-client"}, "invalid_client"),
            ({"resource": "https://evil.example/mcp"}, "invalid_target"),
            ({"scope": "mcp:write"}, "invalid_scope"),
        ]
        for overrides, expected_error in wrong_cases:
            flow = issue_authorization_code(client, client_id=client_id, state="state-bad")
            params = {
                "grant_type": "authorization_code",
                "code": flow.code,
                "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": flow.code_verifier,
                "resource": OAUTH_RESOURCE,
                **overrides,
            }
            response = post_token_form(client, params)
            assert response.status_code == 400, response.text
            assert response.json()["error"] == expected_error
            assert "access_token" not in response.json()
            assert oauth_token_rows(test_database_url) == []
            assert oauth_code_rows(test_database_url)[-1]["used_at"] is None

        expired_flow = issue_authorization_code(client, client_id=client_id, state="state-expired")
        fake_clock.advance(seconds=int(OAUTH_CODE_TTL.total_seconds()) + 1)
        expired = post_token_form(
            client,
            {
                "grant_type": "authorization_code",
                "code": expired_flow.code,
                "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": expired_flow.code_verifier,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert expired.status_code == 400
        assert expired.json()["error"] == "invalid_grant"
        assert oauth_token_rows(test_database_url) == []

        reused_flow = issue_authorization_code(client, client_id=client_id, state="state-reuse")
        pair = exchange_authorization_code(client, reused_flow, client_id=client_id)
        reused_grant_id = _token_grant_id(test_database_url, pair.access_token)
        form = {
            "grant_type": "authorization_code",
            "code": reused_flow.code,
            "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": reused_flow.code_verifier,
            "resource": OAUTH_RESOURCE,
        }
        invalid = post_token_form(client, {**form, "code_verifier": "Z" * 43})
        assert invalid.status_code == 400
        assert _mcp_initialize(client, pair.access_token).status_code == 200
        reused_grant = next(row for row in oauth_grant_rows(test_database_url) if row["id"] == reused_grant_id)
        assert reused_grant["revoked_at"] is None

        reused = post_token_form(client, form)
        assert reused.status_code == 400
        assert reused.json()["error"] == "invalid_grant"
        assert _mcp_initialize(client, pair.access_token).status_code == 401
        reused_grant = next(row for row in oauth_grant_rows(test_database_url) if row["id"] == reused_grant_id)
        assert reused_grant["revoked_at"] == fake_clock.now()
        assert oauth_token_rows(test_database_url)[0]["revoked_at"] == fake_clock.now()
        assert len(oauth_token_rows(test_database_url)) == 1


@pytest.mark.parametrize(
    ("code_verifier", "accepted"),
    [
        ("A" * 43, True),
        ("-._~" * 32, True),
        ("a" * 42, False),
        ("a" * 129, False),
        ("a" * 42 + "!", False),
        ("é" * 43, False),
    ],
)
def test_code_exchange_enforces_rfc7636_verifier_grammar(
    test_database_url: str,
    fake_clock: FakeClock,
    code_verifier: str,
    accepted: bool,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-verifier@example.com")
        flow = issue_authorization_code(
            client,
            client_id=client_id,
            state="state-verifier",
            code_verifier=code_verifier,
        )
        response = post_token_form(
            client,
            {
                "grant_type": "authorization_code",
                "code": flow.code,
                "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": code_verifier,
                "resource": OAUTH_RESOURCE,
            },
        )
        if accepted:
            assert response.status_code == 200, response.text
            parse_token_pair(response)
            assert oauth_code_rows(test_database_url)[-1]["used_at"] == fake_clock.now()
        else:
            assert response.status_code == 400, response.text
            assert response.json()["error"] == "invalid_grant"
            assert oauth_token_rows(test_database_url) == []
            assert oauth_code_rows(test_database_url)[-1]["used_at"] is None


def test_refresh_rotates_without_verifier_keeps_history_and_replay_revokes_grant(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-refresh@example.com")
        first = issue_oauth_tokens(client, client_id=client_id, state="state-refresh")
        assert first.expires_in == EXPECTED_ACCESS_EXPIRES_IN
        grant = oauth_grant_rows(test_database_url)[0]

        fake_clock.advance(seconds=int(OAUTH_ACCESS_TTL.total_seconds()) + 1)
        assert _mcp_initialize(client, first.access_token).status_code == 401
        rotated = refresh_oauth_token(client, first.refresh_token, client_id=client_id)
        assert rotated.access_token != first.access_token
        assert rotated.refresh_token != first.refresh_token
        assert rotated.expires_in == EXPECTED_ACCESS_EXPIRES_IN
        assert rotated.scope == "mcp:read"
        assert _mcp_initialize(client, rotated.access_token).status_code == 200
        assert _mcp_initialize(client, first.access_token).status_code == 401

        tokens = oauth_token_rows(test_database_url)
        assert len(tokens) == 2
        assert tokens[0]["used_at"] == fake_clock.now()
        assert tokens[0]["revoked_at"] == fake_clock.now()
        assert tokens[0]["access_token_hash"] == _hash(first.access_token)
        assert tokens[0]["refresh_token_hash"] == _hash(first.refresh_token)
        assert tokens[1]["used_at"] is None
        assert tokens[1]["revoked_at"] is None
        assert tokens[1]["refresh_token_hash"] == _hash(rotated.refresh_token)
        assert oauth_grant_rows(test_database_url)[0]["expires_at"] == grant["expires_at"]

        replay = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": first.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert replay.status_code == 400
        assert replay.json()["error"] == "invalid_grant"
        revoked_grant = oauth_grant_rows(test_database_url)[0]
        assert revoked_grant["revoked_at"] == fake_clock.now()
        assert all(row["revoked_at"] == fake_clock.now() for row in oauth_token_rows(test_database_url))

        after_replay = _mcp_initialize(client, rotated.access_token)
        assert after_replay.status_code == 401
        assert after_replay.headers["www-authenticate"] == EXPECTED_CHALLENGE
        second_refresh = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": rotated.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert second_refresh.status_code == 400
        assert second_refresh.json()["error"] == "invalid_grant"


def test_refresh_respects_absolute_30_day_grant_and_rejects_scope_expansion(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-grant-expiry@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-grant")
        grant_expires_at = oauth_grant_rows(test_database_url)[0]["expires_at"]

        fake_clock.advance(days=29)
        expanded = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": pair.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
                "scope": "mcp:read mcp:write",
            },
        )
        assert expanded.status_code == 400
        assert expanded.json()["error"] == "invalid_scope"
        assert len(oauth_token_rows(test_database_url)) == 1

        rotated = refresh_oauth_token(client, pair.refresh_token, client_id=client_id)
        assert rotated.expires_in == EXPECTED_ACCESS_EXPIRES_IN
        assert oauth_grant_rows(test_database_url)[0]["expires_at"] == grant_expires_at

        fake_clock.advance(days=1, seconds=1)
        expired = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": rotated.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert expired.status_code == 400
        assert expired.json()["error"] == "invalid_grant"
        assert expired.json().get("access_token") is None

        assert client.portal is not None
        cleanup = app.state.oauth_grant_repository.cleanup_expired
        fake_clock.advance(days=29)
        assert client.portal.call(cleanup, fake_clock.now()) == 0
        assert len(oauth_token_rows(test_database_url)) == 2
        fake_clock.advance(days=1)
        assert client.portal.call(cleanup, fake_clock.now()) == 1
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []
        assert oauth_token_rows(test_database_url) == []


def test_concurrent_refresh_detects_replay_and_commits_grant_revocation(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    setup_app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(setup_app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-race@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-race")

    async def scenario() -> tuple[list[httpx.Response], httpx.Response, httpx.Response]:
        app = make_oauth_app(test_database_url, clock=fake_clock)
        payload = (
            f"grant_type=refresh_token&refresh_token={pair.refresh_token}"
            f"&client_id={client_id}&resource={OAUTH_RESOURCE}"
        ).encode()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=OAUTH_ISSUER) as client:
                responses = await asyncio.gather(
                    client.post("/oauth/token", content=payload, headers=OAUTH_FORM_HEADERS),
                    client.post("/oauth/token", content=payload, headers=OAUTH_FORM_HEADERS),
                )
                refreshed = next(response for response in responses if response.status_code == 200)
                access_token = refreshed.json()["access_token"]
                mcp_after = await client.post(
                    "/mcp",
                    headers=oauth_mcp_headers(access_token),
                    json=INITIALIZE_BODY,
                )
                replay = await client.post("/oauth/token", content=payload, headers=OAUTH_FORM_HEADERS)
                return list(responses), mcp_after, replay

    responses, mcp_after, replay = asyncio.run(scenario())
    assert sorted(response.status_code for response in responses) == [200, 400]
    failed = next(response for response in responses if response.status_code == 400)
    assert failed.json()["error"] == "invalid_grant"
    assert oauth_grant_rows(test_database_url)[0]["revoked_at"] == fake_clock.now()
    assert all(row["revoked_at"] == fake_clock.now() for row in oauth_token_rows(test_database_url))
    assert mcp_after.status_code == 401
    assert mcp_after.headers["www-authenticate"] == EXPECTED_CHALLENGE
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"


def test_mcp_oauth_rechecks_token_grant_account_audience_scope_and_never_uses_cookie(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-mcp@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-mcp")

        cookie_only = client.post("/mcp", headers=oauth_mcp_headers(None), json=INITIALIZE_BODY)
        assert cookie_only.status_code == 401
        assert cookie_only.headers["www-authenticate"] == EXPECTED_CHALLENGE
        wrong_bearer = client.post(
            "/mcp",
            headers=oauth_mcp_headers("sai-token"),
            json=INITIALIZE_BODY,
        )
        assert wrong_bearer.status_code == 401
        assert wrong_bearer.headers["www-authenticate"] == EXPECTED_CHALLENGE
        assert _mcp_initialize(client, pair.access_token).status_code == 200

        grant_id = _token_grant_id(test_database_url, pair.access_token)
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "UPDATE oauth_grants SET resource = 'https://evil.example/mcp' WHERE id = %s",
                (grant_id,),
            )
            conn.commit()
        wrong_audience = _mcp_initialize(client, pair.access_token)
        assert wrong_audience.status_code == 401
        assert wrong_audience.headers["www-authenticate"] == EXPECTED_CHALLENGE

        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "UPDATE oauth_grants SET resource = %s, scope = 'openid' WHERE id = %s",
                (OAUTH_RESOURCE, grant_id),
            )
            conn.commit()
        missing_scope = _mcp_initialize(client, pair.access_token)
        assert missing_scope.status_code == 403
        assert missing_scope.json()["detail"] == "mcp_thieu_quyen"
        assert "insufficient_scope" in missing_scope.headers["www-authenticate"]

        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE oauth_grants SET scope = 'mcp:read' WHERE id = %s", (grant_id,))
            conn.commit()
        fake_clock.advance(seconds=int(OAUTH_ACCESS_TTL.total_seconds()) + 1)
        expired = _mcp_initialize(client, pair.access_token)
        assert expired.status_code == 401
        assert expired.headers["www-authenticate"] == EXPECTED_CHALLENGE
        rotated = refresh_oauth_token(client, pair.refresh_token, client_id=client_id)
        rotated_grant_id = _token_grant_id(test_database_url, rotated.access_token)
        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE oauth_grants SET revoked_at = %s WHERE id = %s", (fake_clock.now(), rotated_grant_id))
            conn.commit()
        revoked = _mcp_initialize(client, rotated.access_token)
        assert revoked.status_code == 401
        assert revoked.headers["www-authenticate"] == EXPECTED_CHALLENGE
        revoked_refresh = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": rotated.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert revoked_refresh.status_code == 400

        fresh = issue_oauth_tokens(client, client_id=client_id, state="state-locked")
        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE accounts SET locked = true WHERE email = 'oauth-mcp@example.com'")
            conn.commit()
        locked = _mcp_initialize(client, fresh.access_token)
        assert locked.status_code == 401
        assert locked.headers["www-authenticate"] == EXPECTED_CHALLENGE
        locked_refresh = post_token_form(
            client,
            {
                "grant_type": "refresh_token",
                "refresh_token": fresh.refresh_token,
                "client_id": client_id,
                "resource": OAUTH_RESOURCE,
            },
        )
        assert locked_refresh.status_code == 400
        assert locked_refresh.json()["error"] == "invalid_grant"


def test_mcp_oauth_does_not_inherit_default_rerank(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    base = load_pipeline_config()
    pipeline = base.model_copy(
        update={
            "mcp": base.mcp.model_copy(update={"allow_rerank": True, "default_rerank": True}),
        }
    )
    decision = FakeDecisionClient(rerank_cost_usd=0.001)
    app = make_oauth_app(
        seeded_database,
        clock=fake_clock,
        pipeline=pipeline,
        embedding_client=FakeEmbeddingClient(),
        decision_client=decision,
        openrouter_api_key="sk-or-v1-t10-dummy-key-0123456789",
    )
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-rerank@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-rerank")
        response = oauth_mcp_post(
            client,
            pair.access_token,
            tools_call_body(
                "search_traffic_law",
                {"query": "nồng độ cồn vượt quá 50 miligam trên 100 mililít máu", "limit": 2},
            ),
        )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False
    assert decision.rerank_calls == 0
    assert mcp_call_rows(seeded_database)[0]["rerank_used"] is False
    assert table_count(seeded_database, "budget_reservations") == 0


def test_oauth_account_quota_shared_across_grants_uses_vietnam_day_and_survives_account_deletion(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(seeded_database, clock=fake_clock, mcp_account_daily_quota=3)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-quota@example.com")
        with psycopg.connect(seeded_database) as conn:
            row = conn.execute("SELECT id FROM accounts WHERE email = 'oauth-quota@example.com'").fetchone()
            assert row is not None
            account_id = int(row[0])
            conn.execute(
                "INSERT INTO traces (question, status, account_id, created_at) VALUES ('chat', 'answer', %s, %s)",
                (account_id, fake_clock.now()),
            )
            conn.commit()
        first_grant = issue_oauth_tokens(client, client_id=client_id, state="state-grant-1")
        second_grant = issue_oauth_tokens(client, client_id=client_id, state="state-grant-2")
        assert len(oauth_grant_rows(seeded_database)) == 2

        for token in (first_grant.access_token, second_grant.access_token, first_grant.access_token):
            response = oauth_mcp_post(client, token, tools_call_body("list_documents", {}))
            assert response.status_code == 200, response.text
            assert response.json()["result"]["isError"] is False
        refused = oauth_mcp_post(client, second_grant.access_token, tools_call_body("list_documents", {}))
        assert refused.status_code == 200, refused.text
        assert structured(refused.json()["result"])["error_code"] == "rate_limited"
        assert table_count(seeded_database, "traces") == 1
        assert table_count(seeded_database, "mcp_calls") == 3

        # Qua nửa đêm giờ Việt Nam (09:00 UTC + 8h = 00:00 ICT hôm sau) và refresh token còn hạn.
        fake_clock.advance(hours=8)
        rotated = refresh_oauth_token(client, second_grant.refresh_token, client_id=client_id)
        next_day = oauth_mcp_post(client, rotated.access_token, tools_call_body("list_documents", {}))
        assert next_day.status_code == 200, next_day.text
        assert next_day.json()["result"]["isError"] is False

        calls_before_delete = mcp_call_rows(seeded_database)
        assert len(calls_before_delete) == 4
        assert {row["principal_kind"] for row in calls_before_delete} == {"account"}
        assert {row["account_id"] for row in calls_before_delete} == {account_id}
        with psycopg.connect(seeded_database) as conn:
            conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
            conn.commit()
        calls_after_delete = mcp_call_rows(seeded_database)
        assert len(calls_after_delete) == 4
        assert {row["principal_kind"] for row in calls_after_delete} == {"account"}
        assert {row["account_id"] for row in calls_after_delete} == {None}


def test_oauth_concurrent_last_account_quota_slot_admits_one_across_grants(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    setup_app = make_oauth_app(seeded_database, clock=fake_clock)
    with oauth_http_client(setup_app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-quota-race@example.com")
        first_grant = issue_oauth_tokens(client, client_id=client_id, state="co-race-1")
        second_grant = issue_oauth_tokens(client, client_id=client_id, state="co-race-2")

    async def scenario() -> list[dict[str, Any]]:
        app = make_oauth_app(seeded_database, clock=fake_clock, mcp_account_daily_quota=1)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=OAUTH_ISSUER) as client:
                responses = await asyncio.gather(
                    client.post(
                        "/mcp",
                        headers=oauth_mcp_headers(first_grant.access_token),
                        json=tools_call_body("list_documents", {}, request_id=1),
                    ),
                    client.post(
                        "/mcp",
                        headers=oauth_mcp_headers(second_grant.access_token),
                        json=tools_call_body("list_documents", {}, request_id=2),
                    ),
                )
        return [response.json()["result"] for response in responses]

    results = asyncio.run(scenario())
    assert sum(1 for result in results if result["isError"] is False) == 1
    refused = next(result for result in results if result["isError"] is True)
    assert structured(refused)["error_code"] == "rate_limited"
    calls = mcp_call_rows(seeded_database)
    assert len(calls) == 1
    assert calls[0]["status"] == "ok"
    assert calls[0]["principal_kind"] == "account"


def test_grant_cleanup_respects_batch_limit_preserves_early_revoked_and_keeps_mcp_calls(
    seeded_database: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(seeded_database, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="oauth-cleanup@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-early-revoke")
        called = oauth_mcp_post(client, pair.access_token, tools_call_body("list_documents", {}))
        assert called.status_code == 200, called.text
        assert len(mcp_call_rows(seeded_database)) == 1

        early_grant = oauth_grant_rows(seeded_database)[0]
        early_grant_id = int(early_grant["id"])
        account_id = int(early_grant["account_id"])
        early_expires_at = early_grant["expires_at"]
        revoked_at = fake_clock.now()
        retention = timedelta(days=30)
        expired_cutoff = revoked_at - retention - timedelta(seconds=1)
        with psycopg.connect(seeded_database) as conn:
            conn.execute(
                "UPDATE oauth_grants SET revoked_at = %s WHERE id = %s",
                (revoked_at, early_grant_id),
            )
            conn.execute(
                """
                INSERT INTO oauth_grants (account_id, client_id, resource, scope, created_at, expires_at)
                SELECT %s, %s, %s, 'mcp:read', %s, %s
                FROM generate_series(1, %s)
                """,
                (
                    account_id,
                    client_id,
                    OAUTH_RESOURCE,
                    expired_cutoff - timedelta(days=30),
                    expired_cutoff,
                    501,
                ),
            )
            conn.commit()

        assert client.portal is not None
        cleanup = app.state.oauth_grant_repository.cleanup_expired
        # Đợt 1 chỉ xoá tối đa 500 grant đã hết hạn quá hạn giữ; grant thu hồi sớm vẫn còn.
        assert client.portal.call(cleanup, revoked_at) == 500
        remaining_ids = {int(row["id"]) for row in oauth_grant_rows(seeded_database)}
        assert early_grant_id in remaining_ids
        assert len(remaining_ids) == 2

        # Ngay trước mốc 30 ngày sau hạn tuyệt đối: grant thu hồi sớm vẫn được giữ, grant quá hạn thứ 501 bị xoá.
        just_before = early_expires_at + retention - timedelta(seconds=1)
        assert client.portal.call(cleanup, just_before) == 1
        assert [int(row["id"]) for row in oauth_grant_rows(seeded_database)] == [early_grant_id]
        assert len(mcp_call_rows(seeded_database)) == 1

        # Đúng mốc 30 ngày sau hạn tuyệt đối: grant thu hồi sớm mới bị xoá, mcp_calls không mất.
        at_retention = early_expires_at + retention
        assert client.portal.call(cleanup, at_retention) == 1
        assert oauth_grant_rows(seeded_database) == []
        assert len(mcp_call_rows(seeded_database)) == 1


@pytest.mark.parametrize(("mode", "expected"), [("oauth", [60, 3660]), ("static_token", [])])
def test_orphan_cleanup_loop_schedules_oauth_grant_cleanup_hourly(
    monkeypatch: pytest.MonkeyPatch,
    fake_clock: FakeClock,
    mode: str,
    expected: list[int],
) -> None:
    app = FastAPI()
    app.state.settings = Mock(mcp_auth_mode=mode)
    app.state.clock = fake_clock
    app.state.oauth_grant_repository = AsyncMock()
    start = fake_clock.now()
    elapsed = 0

    async def advance(seconds: int) -> None:
        nonlocal elapsed
        if seconds <= 0 or elapsed >= 3660:
            raise asyncio.CancelledError
        elapsed += seconds
        fake_clock.advance(seconds=seconds)

    # Chỉ thay đồng hồ trong module ứng dụng, không sửa vòng lặp asyncio của tiến trình.
    scheduler = Mock(sleep=advance, CancelledError=asyncio.CancelledError)
    scheduler.get_running_loop.return_value.time.side_effect = lambda: elapsed
    monkeypatch.setattr(app_module, "asyncio", scheduler)
    monkeypatch.setattr(app_module, "_release_orphan_reservations", AsyncMock())
    monkeypatch.setattr(app_module, "_release_orphan_mcp_calls", AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app_module._orphan_cleanup_loop(app))

    calls = app.state.oauth_grant_repository.cleanup_expired.await_args_list
    assert [call.args[0] for call in calls] == [start + timedelta(seconds=s) for s in expected]
