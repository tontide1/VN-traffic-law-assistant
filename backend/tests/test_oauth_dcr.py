"""Hợp đồng Chặng 2 T08: Dynamic Client Registration cho public client + PKCE S256."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.oauth_support import make_oauth_app, oauth_client_rows, oauth_settings
from tests.support import FakeClock
from traffic_law_chatbot.oauth.registration import (
    MAX_OAUTH_CLIENTS_PER_IP,
    MAX_OAUTH_REDIRECT_URI_CHARS,
    MAX_OAUTH_REDIRECT_URIS,
    MAX_OAUTH_REGISTER_BODY_BYTES,
    OAUTH_REGISTER_IP_LIMIT,
    OAUTH_UNUSED_CLIENT_TTL,
)
from traffic_law_chatbot.security.client_ip import client_ip_hash

VALID_REGISTRATION: dict[str, Any] = {
    "client_name": "Ứng dụng thử nghiệm",
    "redirect_uris": ["https://client.example/callback"],
    "token_endpoint_auth_method": "none",
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "scope": "mcp:read",
}


def _register(client: TestClient, payload: object) -> httpx.Response:
    return client.post("/oauth/register", json=payload)


def test_register_creates_public_pkce_client_and_stores_hmac_ip(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    settings = oauth_settings(test_database_url)
    app = make_oauth_app(test_database_url, clock=fake_clock)
    payload = {
        **VALID_REGISTRATION,
        "redirect_uris": [
            "https://client.example/callback?state=1",
            "https://client.example/other",
        ],
    }
    with TestClient(app, client=("203.0.113.9", 50000)) as client:
        response = _register(client, payload)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["client_name"] == payload["client_name"]
    assert body["redirect_uris"] == payload["redirect_uris"]
    assert body["token_endpoint_auth_method"] == "none"
    assert body["grant_types"] == ["authorization_code", "refresh_token"]
    assert body["response_types"] == ["code"]
    assert body["scope"] == "mcp:read"
    assert isinstance(body["client_id"], str) and len(body["client_id"]) >= 24
    assert body["client_id_issued_at"] == int(fake_clock.now().timestamp())
    assert "client_secret" not in body

    rows = oauth_client_rows(test_database_url)
    assert len(rows) == 1
    row = rows[0]
    assert row["client_id"] == body["client_id"]
    assert row["client_name"] == payload["client_name"]
    assert row["redirect_uris"] == payload["redirect_uris"]
    assert row["token_endpoint_auth_method"] == "none"
    assert row["created_at"] == fake_clock.now()
    assert row["last_used_at"] is None
    assert row["client_ip_hash"] == client_ip_hash("203.0.113.9", settings)
    assert "203.0.113.9" not in row["client_ip_hash"]


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"redirect_uris": ["http://client.example/callback"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://*.client.example/callback"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://client.example/callback#fragment"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["https://user:pass@client.example/callback"]}, "invalid_redirect_uri"),
        ({"redirect_uris": ["javascript:alert(1)"]}, "invalid_redirect_uri"),
        ({"redirect_uris": "https://client.example/callback"}, "invalid_redirect_uri"),
        ({"redirect_uris": []}, "invalid_redirect_uri"),
        (
            {"redirect_uris": [f"https://client.example/cb{index}" for index in range(MAX_OAUTH_REDIRECT_URIS + 1)]},
            "invalid_redirect_uri",
        ),
        (
            {"redirect_uris": ["https://client.example/" + "a" * MAX_OAUTH_REDIRECT_URI_CHARS]},
            "invalid_redirect_uri",
        ),
        ({"token_endpoint_auth_method": "client_secret_basic"}, "invalid_client_metadata"),
        ({"grant_types": ["client_credentials"]}, "invalid_client_metadata"),
        ({"response_types": ["token"]}, "invalid_client_metadata"),
        ({"scope": "openid"}, "invalid_client_metadata"),
        ({"client_name": "x" * 121}, "invalid_client_metadata"),
    ],
)
def test_register_rejects_unsupported_profile_and_unsafe_redirect_uris(
    test_database_url: str,
    overrides: dict[str, object],
    expected_error: str,
) -> None:
    app = make_oauth_app(test_database_url)
    payload = {**VALID_REGISTRATION, **overrides}
    with TestClient(app) as client:
        response = _register(client, payload)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == expected_error
    assert oauth_client_rows(test_database_url) == []


def test_register_rejects_malformed_json_and_non_object_body(test_database_url: str) -> None:
    app = make_oauth_app(test_database_url)
    with TestClient(app) as client:
        for content in (b"{not json", b"", b"[]", b'"x"'):
            response = client.post(
                "/oauth/register",
                content=content,
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 400
            assert response.json()["error"] == "invalid_client_metadata"
    assert oauth_client_rows(test_database_url) == []


def test_loopback_redirects_only_allowed_when_dev_flag_enabled(test_database_url: str) -> None:
    closed_app = make_oauth_app(test_database_url, mcp_oauth_allow_loopback_redirects=False)
    with TestClient(closed_app) as client:
        for uri in ("http://localhost:3000/cb", "http://127.0.0.1:8080/cb"):
            response = _register(client, {**VALID_REGISTRATION, "redirect_uris": [uri]})
            assert response.status_code == 400
            assert response.json()["error"] == "invalid_redirect_uri"
    assert oauth_client_rows(test_database_url) == []

    open_app = make_oauth_app(test_database_url, mcp_oauth_allow_loopback_redirects=True)
    with TestClient(open_app) as client:
        for uri in ("http://localhost:3000/cb", "http://127.0.0.1:8080/cb"):
            response = _register(client, {**VALID_REGISTRATION, "redirect_uris": [uri]})
            assert response.status_code == 201, response.text
        for uri in (
            "http://[::1]:3000/cb",
            "http://localhost.evil.test/cb",
            "http://127.0.0.2/cb",
            "http://client.example/cb",
        ):
            response = _register(client, {**VALID_REGISTRATION, "redirect_uris": [uri]})
            assert response.status_code == 400
            assert response.json()["error"] == "invalid_redirect_uri"
    assert len(oauth_client_rows(test_database_url)) == 2


def test_register_rate_limits_per_hmac_ip_and_recovers_after_window(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    invalid = {**VALID_REGISTRATION, "redirect_uris": ["http://client.example/callback"]}
    with TestClient(app, client=("203.0.113.9", 50000)) as client:
        for _ in range(OAUTH_REGISTER_IP_LIMIT):
            response = _register(client, invalid)
            assert response.status_code == 400
        limited = _register(client, VALID_REGISTRATION)
        assert limited.status_code == 429
        assert limited.json()["error"] == "rate_limited"
        assert oauth_client_rows(test_database_url) == []

        fake_clock.advance(hours=1, seconds=1)
        allowed = _register(client, VALID_REGISTRATION)
        assert allowed.status_code == 201, allowed.text


def test_register_limits_clients_per_ip_and_prunes_unused_after_ttl(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with TestClient(app, client=("203.0.113.9", 50000)) as client:
        client_ids: list[str] = []
        for index in range(MAX_OAUTH_CLIENTS_PER_IP):
            payload = {
                **VALID_REGISTRATION,
                "client_name": f"client-{index}",
                "redirect_uris": [f"https://client.example/cb{index}"],
            }
            response = _register(client, payload)
            assert response.status_code == 201, response.text
            client_ids.append(response.json()["client_id"])

        fake_clock.advance(hours=1, seconds=1)
        over_limit = _register(client, VALID_REGISTRATION)
        assert over_limit.status_code == 429
        assert over_limit.json()["error"] == "rate_limited"
        assert len(oauth_client_rows(test_database_url)) == MAX_OAUTH_CLIENTS_PER_IP

        used_id = client_ids[0]
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "UPDATE oauth_clients SET last_used_at = %s WHERE client_id = %s",
                (fake_clock.now(), used_id),
            )
            conn.commit()
        fake_clock.set(fake_clock.now() + OAUTH_UNUSED_CLIENT_TTL + timedelta(seconds=1))
        after_cleanup = _register(client, VALID_REGISTRATION)
        assert after_cleanup.status_code == 201, after_cleanup.text

        remaining_ids = {row["client_id"] for row in oauth_client_rows(test_database_url)}
        assert used_id in remaining_ids
        assert after_cleanup.json()["client_id"] in remaining_ids
        assert len(remaining_ids) == 2
        assert set(client_ids[1:]).isdisjoint(remaining_ids)


def test_register_concurrent_requests_respect_ip_cap_with_one_slot_left(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    settings = oauth_settings(test_database_url)
    ip_hash = client_ip_hash("203.0.113.9", settings)
    with psycopg.connect(test_database_url) as conn:
        for index in range(MAX_OAUTH_CLIENTS_PER_IP - 1):
            conn.execute(
                """
                INSERT INTO oauth_clients (
                    client_id, client_name, redirect_uris, token_endpoint_auth_method,
                    client_ip_hash, created_at
                )
                VALUES (%s, %s, %s, 'none', %s, %s)
                """,
                (
                    f"existing-{index}",
                    f"existing-{index}",
                    ["https://client.example/existing"],
                    ip_hash,
                    fake_clock.now(),
                ),
            )
        conn.commit()

    # Cửa sổ rate limit mới tinh: cả hai request cùng lọt limiter, chỉ còn đúng 1 suất quota theo IP.
    app = make_oauth_app(test_database_url, clock=fake_clock)

    async def run() -> list[httpx.Response]:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 50000))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:

                async def register(index: int) -> httpx.Response:
                    return await client.post(
                        "/oauth/register",
                        json={
                            **VALID_REGISTRATION,
                            "client_name": f"race-{index}",
                            "redirect_uris": [f"https://client.example/race{index}"],
                        },
                    )

                return list(await asyncio.gather(*(register(index) for index in range(2))))

    responses = asyncio.run(run())
    assert sorted(response.status_code for response in responses) == [201, 429]
    limited = next(response for response in responses if response.status_code == 429)
    assert limited.json()["error"] == "rate_limited"
    rows = oauth_client_rows(test_database_url)
    assert len(rows) == MAX_OAUTH_CLIENTS_PER_IP
    assert [row["client_name"] for row in rows if row["client_name"].startswith("race-")] in (
        ["race-0"],
        ["race-1"],
    )


def test_register_rejects_oversized_content_length(test_database_url: str) -> None:
    app = make_oauth_app(test_database_url)
    with TestClient(app) as client:
        response = client.post(
            "/oauth/register",
            content=b"{" + b" " * MAX_OAUTH_REGISTER_BODY_BYTES + b"}",
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 413
    assert oauth_client_rows(test_database_url) == []


def test_oversized_stream_is_rejected_without_draining_upload(test_database_url: str) -> None:
    async def run() -> None:
        app = make_oauth_app(test_database_url)
        reads = 0

        async def upload() -> AsyncIterator[bytes]:
            nonlocal reads
            for _ in range(16):
                reads += 1
                yield b" " * (MAX_OAUTH_REGISTER_BODY_BYTES // 2)

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
                response = await client.post(
                    "/oauth/register",
                    content=upload(),
                    headers={"Content-Type": "application/json"},
                )
        assert response.status_code == 413
        assert reads <= 3

    asyncio.run(run())
    assert oauth_client_rows(test_database_url) == []
