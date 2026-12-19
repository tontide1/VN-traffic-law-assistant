"""Helper test OAuth Chặng 2: app thật trên PostgreSQL, issuer HTTPS cố định."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.oauth.metadata import MCP_OAUTH_SCOPE

OAUTH_ISSUER = "https://mcp.example.test"
OAUTH_RESOURCE = f"{OAUTH_ISSUER}/mcp"
OAUTH_RESOURCE_METADATA_URL = f"{OAUTH_ISSUER}/.well-known/oauth-protected-resource"
OAUTH_TEST_ORIGIN = OAUTH_ISSUER
DEFAULT_CLIENT_REDIRECT_URI = "https://client.example/callback"
OAUTH_FORM_HEADERS = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
OAUTH_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": "127.0.0.1:8000",
}


def oauth_settings(database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "mcp_auth_mode": "oauth",
        "cookie_secure": True,
        "mcp_oauth_issuer": OAUTH_ISSUER,
        "mcp_allowed_hosts": "127.0.0.1,mcp.example.test",
        "allowed_origins": f"{OAUTH_ISSUER},http://localhost:5173,http://127.0.0.1:5173",
        "settings_key": "oauth-test-settings-key",
        "bootstrap_super_admin_email": "",
        "bootstrap_super_admin_password": "",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def make_oauth_app(
    database_url: str,
    *,
    clock: Any = None,
    pipeline: Any = None,
    embedding_client: Any = None,
    decision_client: Any = None,
    llm_client: Any = None,
    **overrides: Any,
) -> FastAPI:
    return create_app(
        settings=oauth_settings(database_url, **overrides),
        pipeline=pipeline,
        clock=clock,
        embedding_client=embedding_client
        or FakeEmbeddingClient(error=AssertionError("OAuth không được gọi embedding")),
        decision_client=decision_client
        or FakeDecisionClient(
            gate_error=AssertionError("OAuth không được gọi Jev gate"),
            rerank_error=AssertionError("OAuth không được gọi Jev rerank"),
        ),
        llm_client=llm_client or FakeLLMClient(error=AssertionError("OAuth không được gọi LLM")),
    )


def oauth_http_client(app: FastAPI) -> TestClient:
    """Client HTTPS thật để cookie Secure được gửi đúng như trình duyệt; không tự theo redirect."""
    return TestClient(
        app,
        base_url=OAUTH_ISSUER,
        client=("127.0.0.1", 50000),
        follow_redirects=False,
    )


def oauth_client_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_clients ORDER BY created_at, client_id").fetchall())


def oauth_consent_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_consent_requests ORDER BY created_at").fetchall())


def oauth_grant_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_grants ORDER BY id").fetchall())


def oauth_token_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_tokens ORDER BY id").fetchall())


def oauth_code_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_codes ORDER BY created_at").fetchall())


def login_oauth_account(
    client: TestClient,
    *,
    email: str = "oauth@example.com",
    password: str = "matkhau123",
    register: bool = True,
    origin: str = OAUTH_TEST_ORIGIN,
) -> str:
    """Đăng ký (tuỳ chọn) rồi đăng nhập thật để nhận cookie phiên Secure."""
    if register:
        client.post(
            "/api/auth/register",
            json={"email": email, "password": password},
            headers={"Origin": origin},
        )
    response = client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
        headers={"Origin": origin},
    )
    assert response.status_code == 200, response.text
    set_cookie = response.headers.get("set-cookie", "")
    assert "Secure" in set_cookie and "HttpOnly" in set_cookie, set_cookie
    return response.cookies.get("tlc_session") or ""


def register_oauth_client(
    client: TestClient,
    *,
    client_name: str = "Ứng dụng thử nghiệm",
    redirect_uris: tuple[str, ...] = (DEFAULT_CLIENT_REDIRECT_URI,),
) -> str:
    response = client.post(
        "/oauth/register",
        json={
            "client_name": client_name,
            "redirect_uris": list(redirect_uris),
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": MCP_OAUTH_SCOPE,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def pkce_pair(verifier: str | None = None) -> tuple[str, str]:
    if verifier is None:
        verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("utf-8")).digest()).decode("ascii")
    return verifier, challenge.rstrip("=")


def authorize_params(
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_CLIENT_REDIRECT_URI,
    code_challenge: str,
    state: str | None = "state-1",
    scope: str | None = MCP_OAUTH_SCOPE,
    resource: str | None = OAUTH_RESOURCE,
    code_challenge_method: str | None = "S256",
    response_type: str | None = "code",
) -> dict[str, str]:
    params: dict[str, object] = {
        "response_type": response_type,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "resource": resource,
    }
    return {key: value for key, value in params.items() if value is not None}


def begin_authorization(client: TestClient, params: dict[str, object]) -> httpx.Response:
    return client.get("/oauth/authorize", params=params)


def consent_details(
    client: TestClient,
    request_id: str,
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.get("/oauth/consent", params={"request_id": request_id}, headers=headers)


def decide_consent(
    client: TestClient,
    request_id: str,
    csrf_nonce: str,
    decision: str = "allow",
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post(
        "/oauth/authorize",
        json={"request_id": request_id, "csrf_nonce": csrf_nonce, "decision": decision},
        headers=headers,
    )


def request_id_from_authorize_redirect(response: httpx.Response) -> str:
    location = response.headers["location"]
    parsed = urlsplit(location)
    assert parsed.path == "/mcp-consent", location
    request_ids = parse_qs(parsed.query).get("request_id") or []
    assert len(request_ids) == 1 and request_ids[0], location
    return request_ids[0]


@dataclass(frozen=True, slots=True)
class AuthorizationCodeFlow:
    code: str
    code_verifier: str
    redirect_uri: str
    state: str
    request_id: str
    csrf_nonce: str
    redirect_url: str
    scope: str


def issue_authorization_code(
    client: TestClient,
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_CLIENT_REDIRECT_URI,
    state: str = "state-1",
    scope: str | None = MCP_OAUTH_SCOPE,
    origin: str = OAUTH_TEST_ORIGIN,
    code_verifier: str | None = None,
) -> AuthorizationCodeFlow:
    """Đi trọn luồng ASGI thật: authorize → login cookie → consent → đổi lấy code PKCE (T10 dùng lại)."""
    code_verifier, code_challenge = pkce_pair(code_verifier)
    params = authorize_params(
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        state=state,
        scope=scope,
    )
    started = begin_authorization(client, params)
    assert started.status_code == 302, started.text
    request_id = request_id_from_authorize_redirect(started)
    # GET fetch của trình duyệt có thể không gửi Origin; cookie Secure vẫn được gửi qua HTTPS.
    details = consent_details(client, request_id)
    assert details.status_code == 200, details.text
    consent_payload = details.json()
    csrf_nonce = consent_payload["csrf_nonce"]
    decided = decide_consent(client, request_id, csrf_nonce, "allow", headers={"Origin": origin})
    assert decided.status_code == 200, decided.text
    redirect_url = decided.json()["redirect_url"]
    query = parse_qs(urlsplit(redirect_url).query)
    codes = query.get("code") or []
    assert len(codes) == 1 and codes[0], redirect_url
    assert query.get("state") == [state], redirect_url
    return AuthorizationCodeFlow(
        code=codes[0],
        code_verifier=code_verifier,
        redirect_uri=redirect_uri,
        state=state,
        request_id=request_id,
        csrf_nonce=csrf_nonce,
        redirect_url=redirect_url,
        scope=str(consent_payload["scope"]),
    )


@dataclass(frozen=True, slots=True)
class OAuthTokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    scope: str


def post_token_form(client: TestClient, params: dict[str, str]) -> httpx.Response:
    return client.post(
        "/oauth/token",
        content=urlencode(params).encode("utf-8"),
        headers=OAUTH_FORM_HEADERS,
    )


def parse_token_pair(response: httpx.Response) -> OAuthTokenPair:
    assert response.status_code == 200, response.text
    payload = response.json()
    return OAuthTokenPair(
        access_token=str(payload["access_token"]),
        refresh_token=str(payload["refresh_token"]),
        expires_in=int(payload["expires_in"]),
        scope=str(payload["scope"]),
    )


def exchange_authorization_code(
    client: TestClient,
    flow: AuthorizationCodeFlow,
    *,
    client_id: str,
    redirect_uri: str | None = None,
    code_verifier: str | None = None,
    resource: str = OAUTH_RESOURCE,
    scope: str | None = None,
) -> OAuthTokenPair:
    params = {
        "grant_type": "authorization_code",
        "code": flow.code,
        "redirect_uri": redirect_uri or flow.redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier or flow.code_verifier,
        "resource": resource,
    }
    if scope is not None:
        params["scope"] = scope
    return parse_token_pair(post_token_form(client, params))


def refresh_oauth_token(
    client: TestClient,
    refresh_token: str,
    *,
    client_id: str,
    resource: str = OAUTH_RESOURCE,
    scope: str | None = None,
) -> OAuthTokenPair:
    params = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "resource": resource,
    }
    if scope is not None:
        params["scope"] = scope
    return parse_token_pair(post_token_form(client, params))


def issue_oauth_tokens(
    client: TestClient,
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_CLIENT_REDIRECT_URI,
    state: str = "state-1",
    scope: str | None = None,
) -> OAuthTokenPair:
    flow = issue_authorization_code(
        client,
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=state,
        scope=scope,
    )
    return exchange_authorization_code(client, flow, client_id=client_id)


def oauth_mcp_headers(access_token: str | None, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(OAUTH_MCP_HEADERS)
    if access_token is not None:
        headers["Authorization"] = f"Bearer {access_token}"
    if extra:
        headers.update(extra)
    return headers


def oauth_mcp_post(
    client: httpx.Client,
    access_token: str | None,
    body: dict[str, Any],
    *,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post("/mcp", headers=oauth_mcp_headers(access_token, extra=extra_headers), json=body)
