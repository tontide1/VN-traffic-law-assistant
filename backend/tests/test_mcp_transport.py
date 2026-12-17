"""Hợp đồng biên HTTP `/mcp` Chặng 1: Streamable HTTP stateless, ma trận auth và Host/Origin."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.mcp_support import async_mcp_client
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.api.mcp_transport import MAX_MCP_REQUEST_BODY_BYTES
from traffic_law_chatbot.config import Settings

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": "127.0.0.1:8000",
}
INITIALIZE_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test-client", "version": "1.0"},
    },
}
INITIALIZED_NOTIFICATION = {"jsonrpc": "2.0", "method": "notifications/initialized"}
STATIC_TOKEN = "mcp-test-token-0123456789abcdefghijklmnopqrstuvwxyz"


def _make_app(database_url: str, **overrides: object) -> FastAPI:
    return create_app(settings=Settings(database_url=database_url, **overrides))


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000))


def test_disabled_by_default_has_no_mcp_route(test_database_url: str) -> None:
    app = _make_app(test_database_url)
    with _client(app) as client:
        response = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY)
    assert response.status_code == 404


def test_none_mode_completes_stateless_handshake(test_database_url: str) -> None:
    app = _make_app(test_database_url, mcp_auth_mode="none")
    with _client(app) as client:
        initialized = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY)
        assert initialized.status_code == 200, initialized.text
        assert initialized.headers["content-type"] == "application/json"
        assert "mcp-session-id" not in initialized.headers
        payload = initialized.json()
        assert payload["result"]["protocolVersion"] == "2025-11-25"
        assert payload["result"]["serverInfo"]["name"]

        acknowledged = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZED_NOTIFICATION)
        assert acknowledged.status_code == 202, acknowledged.text
        assert acknowledged.content == b""

        listed = client.post("/mcp", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed.status_code == 200, listed.text
        tools = listed.json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == {
            "list_documents",
            "get_document",
            "lookup_legal_address",
            "search_traffic_law",
        }
        assert all(tool["annotations"]["readOnlyHint"] is True for tool in tools)


@pytest.mark.parametrize(
    "overrides",
    [
        {"mcp_auth_mode": "oauth"},
        {"mcp_auth_mode": "oauth", "cookie_secure": False, "mcp_oauth_issuer": "https://mcp.example.test"},
        {"mcp_auth_mode": "oauth", "cookie_secure": True},
        {
            "mcp_auth_mode": "oauth",
            "cookie_secure": True,
            "mcp_oauth_issuer": "https://mcp.example.test",
            "mcp_static_token": STATIC_TOKEN,
        },
        {"mcp_auth_mode": "oauth_or_static"},
        {"mcp_auth_mode": "none", "cookie_secure": True},
        {"mcp_auth_mode": "static_token", "mcp_static_token": "short", "cookie_secure": False},
        {
            "mcp_auth_mode": "static_token",
            "mcp_static_token": "x" * 40,
            "cookie_secure": False,
        },
        {
            "mcp_auth_mode": "static_token",
            "mcp_static_token": "a-strong-looking-token-0123456789abcdef",
            "cookie_secure": True,
        },
    ],
)
def test_mcp_auth_configuration_fails_closed(test_database_url: str, overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Settings(database_url=test_database_url, **overrides)


def test_none_mode_checks_host_origin_and_rejects_proxy_headers(test_database_url: str) -> None:
    app = _make_app(test_database_url, mcp_auth_mode="none")
    with _client(app) as client:
        bad_host = client.post("/mcp", headers={**MCP_HEADERS, "Host": "evil.example"}, json=INITIALIZE_BODY)
        assert bad_host.status_code == 403

        bad_origin = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Origin": "https://evil.example"},
            json=INITIALIZE_BODY,
        )
        assert bad_origin.status_code == 403

        bad_origin_get = client.get(
            "/mcp",
            headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
        )
        assert bad_origin_get.status_code == 403

        missing_origin = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY)
        assert missing_origin.status_code == 200, missing_origin.text

        same_origin = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Origin": "http://127.0.0.1:8000"},
            json=INITIALIZE_BODY,
        )
        assert same_origin.status_code == 200, same_origin.text

        for proxy_header in (
            {"X-Forwarded-For": "203.0.113.9"},
            {"X-Forwarded-Proto": "https"},
            {"X-Forwarded-Host": "mcp.example.com"},
            {"Forwarded": "for=203.0.113.9"},
            {"X-Real-IP": "203.0.113.9"},
            {"Via": "1.1 proxy"},
        ):
            response = client.post("/mcp", headers={**MCP_HEADERS, **proxy_header}, json=INITIALIZE_BODY)
            assert response.status_code == 403, proxy_header

    remote_app = _make_app(test_database_url, mcp_auth_mode="none")
    with TestClient(remote_app, client=("10.0.0.5", 50000)) as remote_client:
        assert remote_client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY).status_code == 403


def test_mcp_transport_method_version_and_error_classes(test_database_url: str) -> None:
    app = _make_app(test_database_url, mcp_auth_mode="none")
    with _client(app) as client:
        get_response = client.get("/mcp", headers={"Host": "127.0.0.1:8000", "Accept": "text/event-stream"})
        assert get_response.status_code == 405
        assert get_response.headers["allow"] == "POST"

        bad_version = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "MCP-Protocol-Version": "1999-01-01"},
            json=INITIALIZE_BODY,
        )
        assert bad_version.status_code == 400

        malformed = client.post("/mcp", headers=MCP_HEADERS, content=b"{not json")
        assert malformed.status_code == 400
        assert malformed.json()["error"]["code"] == -32700

        unknown_method = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "MCP-Protocol-Version": "2025-11-25"},
            json={"jsonrpc": "2.0", "id": 9, "method": "khong_ton_tai"},
        )
        assert unknown_method.status_code == 200
        assert unknown_method.json()["error"]["code"] == -32601

        wrong_content_type = client.post(
            "/mcp",
            headers={"Accept": "application/json", "Content-Type": "text/plain", "Host": "127.0.0.1:8000"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert wrong_content_type.status_code == 400

        oversized = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            content=b"x" * (MAX_MCP_REQUEST_BODY_BYTES + 1),
        )
        assert oversized.status_code == 413


def test_oversized_stream_is_rejected_without_draining_the_upload(test_database_url: str) -> None:
    async def run() -> None:
        app = _make_app(test_database_url, mcp_auth_mode="none")
        reads = 0

        async def upload() -> AsyncIterator[bytes]:
            nonlocal reads
            for _ in range(32):
                reads += 1
                yield b"x" * (MAX_MCP_REQUEST_BODY_BYTES // 2)

        async with app.router.lifespan_context(app), async_mcp_client(app) as client:
            response = await client.post("/mcp", content=upload())
            assert response.status_code == 413
            assert reads <= 3

    asyncio.run(run())


def test_static_token_requires_bearer_and_ignores_session_cookie(test_database_url: str) -> None:
    app = _make_app(test_database_url, mcp_auth_mode="static_token", mcp_static_token=STATIC_TOKEN)
    with _client(app) as client:
        missing = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY)
        assert missing.status_code == 401
        assert missing.headers["www-authenticate"].startswith("Bearer")

        wrong = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": "Bearer sai-token"},
            json=INITIALIZE_BODY,
        )
        assert wrong.status_code == 401

        wrong_scheme = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": f"Basic {STATIC_TOKEN}"},
            json=INITIALIZE_BODY,
        )
        assert wrong_scheme.status_code == 401

        registered = client.post(
            "/api/auth/register",
            json={"email": "mcp-cookie@example.com", "password": "matkhau123"},
        )
        assert registered.status_code == 200, registered.text
        assert client.cookies.get("tlc_session")
        cookie_only = client.post("/mcp", headers=MCP_HEADERS, json=INITIALIZE_BODY)
        assert cookie_only.status_code == 401

        token = f"Bearer {STATIC_TOKEN}"
        accepted = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": token},
            json=INITIALIZE_BODY,
        )
        assert accepted.status_code == 200, accepted.text

        bad_origin = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": token, "Origin": "https://evil.example"},
            json=INITIALIZE_BODY,
        )
        assert bad_origin.status_code == 403

        oversized = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Authorization": token},
            content=b"x" * (MAX_MCP_REQUEST_BODY_BYTES + 1),
        )
        assert oversized.status_code == 413


def test_static_token_allows_explicit_mcp_host(test_database_url: str) -> None:
    app = _make_app(
        test_database_url,
        mcp_auth_mode="static_token",
        mcp_static_token=STATIC_TOKEN,
        mcp_allowed_hosts="mcp.example.test:443",
    )
    headers = {**MCP_HEADERS, "Host": "mcp.example.test", "Authorization": f"Bearer {STATIC_TOKEN}"}
    with _client(app) as client:
        accepted = client.post("/mcp", headers=headers, json=INITIALIZE_BODY)
        assert accepted.status_code == 200, accepted.text
        rejected = client.post(
            "/mcp",
            headers={**headers, "Host": "other.example.test"},
            json=INITIALIZE_BODY,
        )
        assert rejected.status_code == 403


def test_mcp_settings_read_env_names_without_leaking_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTH_MODE", "static_token")
    monkeypatch.setenv("MCP_STATIC_TOKEN", STATIC_TOKEN)
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "mcp.example.test:443")
    settings = Settings(_env_file=None)
    assert settings.mcp_auth_mode == "static_token"
    assert settings.mcp_allowed_hosts_list == ["mcp.example.test:443"]
    assert STATIC_TOKEN not in repr(settings)
    assert STATIC_TOKEN not in str(settings)

    monkeypatch.delenv("MCP_AUTH_MODE")
    monkeypatch.delenv("MCP_STATIC_TOKEN")
    monkeypatch.delenv("MCP_ALLOWED_HOSTS")
    assert Settings(_env_file=None).mcp_auth_mode == "disabled"
