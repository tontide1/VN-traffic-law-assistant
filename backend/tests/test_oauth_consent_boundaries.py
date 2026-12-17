"""Hồi quy biên T09: giới hạn consent theo IP, dọn hết hạn có trần, giao dịch client dùng và client bị dọn."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest

from tests.oauth_support import (
    DEFAULT_CLIENT_REDIRECT_URI,
    OAUTH_RESOURCE,
    OAUTH_TEST_ORIGIN,
    authorize_params,
    begin_authorization,
    consent_details,
    decide_consent,
    login_oauth_account,
    make_oauth_app,
    oauth_client_rows,
    oauth_consent_rows,
    oauth_http_client,
    register_oauth_client,
    request_id_from_authorize_redirect,
)
from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.api.oauth import OAUTH_AUTHORIZE_IP_LIMIT, OAUTH_AUTHORIZE_IP_WINDOW
from traffic_law_chatbot.db.oauth_clients import OAuthClientRepository
from traffic_law_chatbot.db.oauth_consent import (
    EXPIRED_CONSENT_CLEANUP_BATCH,
    OAuthConsentRepository,
)
from traffic_law_chatbot.oauth.consent import OAUTH_CONSENT_TTL, hash_oauth_secret

# Cặp PKCE S256 hợp lệ theo RFC 7636: challenge 43 ký tự base64url không đệm.
PKCE_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def _authorize_params(client_id: str, *, state: str = "state-boundary") -> dict[str, str]:
    assert len(PKCE_CHALLENGE) == 43
    return authorize_params(client_id=client_id, code_challenge=PKCE_CHALLENGE, state=state)


def test_authorize_rate_limits_per_hmac_ip_before_creating_consent(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        params = _authorize_params(client_id)
        for _ in range(OAUTH_AUTHORIZE_IP_LIMIT):
            response = begin_authorization(client, params)
            assert response.status_code == 302, response.text
        assert len(oauth_consent_rows(test_database_url)) == OAUTH_AUTHORIZE_IP_LIMIT

        limited = begin_authorization(client, params)
        assert limited.status_code == 429
        assert limited.json()["error"] == "rate_limited"
        assert "no-store" in limited.headers["cache-control"]
        assert "location" not in limited.headers
        assert len(oauth_consent_rows(test_database_url)) == OAUTH_AUTHORIZE_IP_LIMIT

        # Địa chỉ IP khác (qua proxy tin cậy) có khoá HMAC riêng nên không bị chặn.
        other_ip = client.get(
            "/oauth/authorize",
            params=params,
            headers={"X-Real-IP": "203.0.113.50"},
        )
        assert other_ip.status_code == 302, other_ip.text
        assert len(oauth_consent_rows(test_database_url)) == OAUTH_AUTHORIZE_IP_LIMIT + 1

        fake_clock.advance(seconds=int(OAUTH_AUTHORIZE_IP_WINDOW.total_seconds()) + 1)
        recovered = begin_authorization(client, params)
        assert recovered.status_code == 302, recovered.text


def test_authorize_bounded_cleanup_keeps_live_and_used_consent_semantics(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client)
        params = _authorize_params(client_id)

        used_started = begin_authorization(client, params)
        assert used_started.status_code == 302, used_started.text
        used_request_id = request_id_from_authorize_redirect(used_started)
        details = consent_details(client, used_request_id)
        assert details.status_code == 200, details.text
        nonce = details.json()["csrf_nonce"]
        denied = decide_consent(
            client,
            used_request_id,
            nonce,
            "deny",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert denied.status_code == 200, denied.text

        live_started = begin_authorization(client, params)
        assert live_started.status_code == 302, live_started.text
        live_request_id = request_id_from_authorize_redirect(live_started)

        expired_total = EXPIRED_CONSENT_CLEANUP_BATCH + 17
        expired_at = fake_clock.now() - timedelta(seconds=1)
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                """
                INSERT INTO oauth_consent_requests (
                    request_id_hash, client_id, redirect_uri, resource, scope, code_challenge,
                    state, created_at, expires_at
                )
                SELECT 'expired-' || g, %s, %s, %s, 'mcp:read', %s, 'state-expired', %s, %s
                FROM generate_series(1, %s) AS g
                """,
                (
                    client_id,
                    DEFAULT_CLIENT_REDIRECT_URI,
                    OAUTH_RESOURCE,
                    PKCE_CHALLENGE,
                    expired_at,
                    expired_at,
                    expired_total,
                ),
            )
            conn.commit()

        def expired_rows() -> int:
            with psycopg.connect(test_database_url) as conn:
                row = conn.execute(
                    "SELECT count(*) FROM oauth_consent_requests WHERE expires_at <= %s",
                    (fake_clock.now(),),
                ).fetchone()
            return int(row[0])

        assert expired_rows() == expired_total
        cleaned_started = begin_authorization(client, params)
        assert cleaned_started.status_code == 302, cleaned_started.text
        assert expired_rows() == expired_total - EXPIRED_CONSENT_CLEANUP_BATCH

        used_hash = hash_oauth_secret(used_request_id)
        live_hash = hash_oauth_secret(live_request_id)
        cleaned_hash = hash_oauth_secret(request_id_from_authorize_redirect(cleaned_started))
        rows = {row["request_id_hash"]: row for row in oauth_consent_rows(test_database_url)}
        assert rows[used_hash]["used_at"] is not None
        assert rows[live_hash]["used_at"] is None
        assert rows[cleaned_hash]["used_at"] is None

        # Consent còn sống vẫn dùng được; consent đã tiêu thụ vẫn từ chối dùng lại.
        assert consent_details(client, live_request_id).status_code == 200
        replay = decide_consent(
            client,
            used_request_id,
            nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert replay.status_code == 410

        # Lượt kế tiếp dọn nốt phần hết hạn còn lại mà không đụng consent còn sống.
        second_cleaned = begin_authorization(client, params)
        assert second_cleaned.status_code == 302, second_cleaned.text
        assert expired_rows() == 0
        rows_after = {row["request_id_hash"]: row for row in oauth_consent_rows(test_database_url)}
        assert rows_after[used_hash]["used_at"] is not None
        assert rows_after[live_hash]["used_at"] is None


def test_authorize_handles_client_pruned_after_lookup_without_500(
    test_database_url: str,
    fake_clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        original_get = app.state.oauth_client_repository.get

        async def get_then_prune(candidate: str):
            found = await original_get(candidate)
            if found is not None:
                with psycopg.connect(test_database_url) as conn:
                    conn.execute("DELETE FROM oauth_clients WHERE client_id = %s", (candidate,))
                    conn.commit()
            return found

        monkeypatch.setattr(app.state.oauth_client_repository, "get", get_then_prune)
        response = begin_authorization(client, _authorize_params(client_id))
        assert response.status_code == 400, response.text
        assert response.json()["error"] == "invalid_request"
        assert "location" not in response.headers
        assert oauth_consent_rows(test_database_url) == []
        assert oauth_client_rows(test_database_url) == []


def test_consent_create_rolls_back_client_usage_when_insert_fails(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    now = fake_clock.now()

    async def scenario(pool) -> None:
        clients = OAuthClientRepository(pool)
        consent = OAuthConsentRepository(pool)
        await clients.create(
            client_id="client-atomic",
            client_name="Atomic",
            redirect_uris=(DEFAULT_CLIENT_REDIRECT_URI,),
            token_endpoint_auth_method="none",
            client_ip_hash="v1:test",
            created_at=now,
        )
        request_id_hash = hash_oauth_secret("duplicate-request")
        async with pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO oauth_consent_requests (
                    request_id_hash, client_id, redirect_uri, resource, scope, code_challenge,
                    state, created_at, expires_at
                )
                VALUES (%s, %s, %s, %s, 'mcp:read', %s, 'state-existing', %s, %s)
                """,
                (
                    request_id_hash,
                    "client-atomic",
                    DEFAULT_CLIENT_REDIRECT_URI,
                    OAUTH_RESOURCE,
                    PKCE_CHALLENGE,
                    now,
                    now + OAUTH_CONSENT_TTL,
                ),
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            await consent.create(
                request_id_hash=request_id_hash,
                client_id="client-atomic",
                redirect_uri=DEFAULT_CLIENT_REDIRECT_URI,
                resource=OAUTH_RESOURCE,
                scope="mcp:read",
                code_challenge=PKCE_CHALLENGE,
                state=None,
                created_at=now,
                expires_at=now + OAUTH_CONSENT_TTL,
            )
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT last_used_at FROM oauth_clients WHERE client_id = 'client-atomic'"
            )
            row = await cur.fetchone()
        assert row is not None and row[0] is None

    run_with_pool(test_database_url, scenario)
