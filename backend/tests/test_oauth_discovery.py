"""Hợp đồng Chặng 2 T08: oauth fail-closed, WWW-Authenticate và metadata discovery."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.mcp_support import INITIALIZE_BODY, MCP_HEADERS, STATIC_TOKEN
from tests.oauth_support import OAUTH_RESOURCE_METADATA_URL, make_oauth_app
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings


def _expected_challenge() -> str:
    return f'Bearer resource_metadata="{OAUTH_RESOURCE_METADATA_URL}"'


def test_oauth_mode_rejects_unverified_tokens_with_discovery_challenge(test_database_url: str) -> None:
    app = make_oauth_app(test_database_url)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for headers in (
            MCP_HEADERS,
            {**MCP_HEADERS, "Authorization": f"Bearer {STATIC_TOKEN}"},
            {**MCP_HEADERS, "Authorization": "Bearer any-unverified-token"},
            {**MCP_HEADERS, "Authorization": f"Basic {STATIC_TOKEN}"},
            {**MCP_HEADERS, "Cookie": "tlc_session=gia-mao"},
        ):
            response = client.post("/mcp", headers=headers, json=INITIALIZE_BODY)
            assert response.status_code == 401, response.text
            assert response.headers["www-authenticate"] == _expected_challenge()
            assert response.json() == {"detail": "mcp_chua_xac_thuc"}

        get_response = client.get("/mcp", headers={"Host": "127.0.0.1:8000"})
        assert get_response.status_code == 401
        assert get_response.headers["www-authenticate"] == _expected_challenge()

        bad_origin = client.post(
            "/mcp",
            headers={**MCP_HEADERS, "Origin": "https://evil.example"},
            json=INITIALIZE_BODY,
        )
        assert bad_origin.status_code == 403


def test_well_known_metadata_uses_canonical_issuer_and_supported_profile(test_database_url: str) -> None:
    app = make_oauth_app(test_database_url, mcp_oauth_issuer=" HTTPS://MCP.Example.TEST:443/ ")
    with TestClient(app) as client:
        protected = client.get("/.well-known/oauth-protected-resource")
        assert protected.status_code == 200
        assert protected.json() == {
            "resource": "https://mcp.example.test/mcp",
            "authorization_servers": ["https://mcp.example.test"],
            "scopes_supported": ["mcp:read"],
            "bearer_methods_supported": ["header"],
        }

        server = client.get("/.well-known/oauth-authorization-server")
        assert server.status_code == 200
        assert server.json() == {
            "issuer": "https://mcp.example.test",
            "authorization_endpoint": "https://mcp.example.test/oauth/authorize",
            "token_endpoint": "https://mcp.example.test/oauth/token",
            "registration_endpoint": "https://mcp.example.test/oauth/register",
            "scopes_supported": ["mcp:read"],
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }
        assert "client_id_metadata_document_supported" not in server.json()


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"mcp_auth_mode": "none"},
        {"mcp_auth_mode": "static_token", "mcp_static_token": STATIC_TOKEN},
    ],
)
def test_oauth_endpoints_are_not_mounted_outside_oauth_mode(
    test_database_url: str,
    overrides: dict[str, object],
) -> None:
    app = create_app(
        settings=Settings(
            _env_file=None,
            database_url=test_database_url,
            bootstrap_super_admin_email="",
            bootstrap_super_admin_password="",
            **overrides,
        )
    )
    with TestClient(app) as client:
        assert client.get("/.well-known/oauth-protected-resource").status_code == 404
        assert client.get("/.well-known/oauth-authorization-server").status_code == 404
        assert client.post("/oauth/register", json={}).status_code == 404
        assert client.get("/oauth/authorize").status_code == 404
        assert client.post("/oauth/authorize", json={}).status_code == 404
        assert client.get("/oauth/consent").status_code == 404
