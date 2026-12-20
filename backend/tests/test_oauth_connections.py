"""Hợp đồng Chặng 2 T11: quản lý/thu hồi Kết nối OAuth MCP và thu hồi đồng bộ khi bảo mật tài khoản."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx
import psycopg
from argon2 import PasswordHasher as Argon2PasswordHasher
from fastapi.testclient import TestClient

from tests.mcp_support import INITIALIZE_BODY
from tests.oauth_support import (
    OAUTH_FORM_HEADERS,
    OAUTH_ISSUER,
    OAUTH_RESOURCE,
    OAUTH_TEST_ORIGIN,
    authorize_params,
    begin_authorization,
    consent_details,
    exchange_authorization_code,
    issue_authorization_code,
    issue_oauth_tokens,
    login_oauth_account,
    make_oauth_app,
    oauth_code_rows,
    oauth_consent_rows,
    oauth_grant_rows,
    oauth_http_client,
    oauth_mcp_headers,
    oauth_token_rows,
    pkce_pair,
    post_token_form,
    refresh_oauth_token,
    register_oauth_client,
    request_id_from_authorize_redirect,
)
from tests.support import FakeClock
from traffic_law_chatbot.security.passwords import PasswordHasher

PASSWORD_VALUE = "matkhau123"
NEW_PASSWORD = "matkhau456"
ADMIN_PASSWORD = "adminmatkhau1"
WRITE_HEADERS = {"Origin": OAUTH_TEST_ORIGIN, "X-Requested-With": "XMLHttpRequest"}
CONNECTIONS_PATH = "/oauth/account/connections"


@dataclass(frozen=True, slots=True)
class AccountOAuthArtifacts:
    session_token: str
    access_token: str
    refresh_token: str
    code: str
    code_verifier: str
    redirect_uri: str
    consent_request_id: str
    consent_nonce: str


def _mcp_initialize(client: TestClient | httpx.AsyncClient, access_token: str) -> httpx.Response:
    return client.post("/mcp", headers=oauth_mcp_headers(access_token), json=INITIALIZE_BODY)


def _use_session(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set("tlc_session", token)


def _account_id(database_url: str, email: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute("SELECT id FROM accounts WHERE lower(email) = %s", (email.lower(),)).fetchone()
    assert row is not None
    return int(row[0])


def _scalar(database_url: str, query: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _bind_consent(client: TestClient, *, client_id: str, state: str) -> tuple[str, str]:
    _, challenge = pkce_pair()
    started = begin_authorization(
        client,
        authorize_params(client_id=client_id, code_challenge=challenge, state=state),
    )
    assert started.status_code == 302, started.text
    request_id = request_id_from_authorize_redirect(started)
    details = consent_details(client, request_id)
    assert details.status_code == 200, details.text
    return request_id, details.json()["csrf_nonce"]


def _provision_account_oauth(client: TestClient, *, client_id: str, email: str, prefix: str) -> AccountOAuthArtifacts:
    client.cookies.clear()
    session_token = login_oauth_account(client, email=email)
    pair = issue_oauth_tokens(client, client_id=client_id, state=f"state-{prefix}-token")
    flow = issue_authorization_code(client, client_id=client_id, state=f"state-{prefix}-code")
    consent_request_id, consent_nonce = _bind_consent(client, client_id=client_id, state=f"state-{prefix}-consent")
    return AccountOAuthArtifacts(
        session_token=session_token,
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        code=flow.code,
        code_verifier=flow.code_verifier,
        redirect_uri=flow.redirect_uri,
        consent_request_id=consent_request_id,
        consent_nonce=consent_nonce,
    )


def _create_admin_session(client: TestClient, database_url: str, email: str = "admin@example.com") -> str:
    client.cookies.clear()
    registered = client.post(
        "/api/auth/register",
        json={"email": email, "password": ADMIN_PASSWORD},
        headers={"Origin": OAUTH_TEST_ORIGIN},
    )
    assert registered.status_code == 200, registered.text
    with psycopg.connect(database_url) as conn:
        conn.execute("UPDATE accounts SET role = 'super_admin' WHERE lower(email) = %s", (email.lower(),))
    client.cookies.clear()
    logged_in = client.post(
        "/api/admin/session",
        json={"email": email, "password": ADMIN_PASSWORD},
        headers={"Origin": OAUTH_TEST_ORIGIN},
    )
    assert logged_in.status_code == 200, logged_in.text
    token = client.cookies.get("tlc_admin")
    assert token
    return token


def _exchange_code_request(client_id: str, artifacts: AccountOAuthArtifacts) -> dict[str, str]:
    return {
        "grant_type": "authorization_code",
        "code": artifacts.code,
        "redirect_uri": artifacts.redirect_uri,
        "client_id": client_id,
        "code_verifier": artifacts.code_verifier,
        "resource": OAUTH_RESOURCE,
    }


def _refresh_request(client_id: str, refresh_token: str) -> dict[str, str]:
    return {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "resource": OAUTH_RESOURCE,
    }


def test_connections_endpoint_enforces_cookie_origin_ownership_and_returns_contract(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client, client_name="Claude Desktop")
        owner_session = login_oauth_account(client, email="owner@example.com")
        owner_first = issue_oauth_tokens(client, client_id=client_id, state="state-owner-1")
        owner_second = issue_oauth_tokens(client, client_id=client_id, state="state-owner-2")
        grants = oauth_grant_rows(test_database_url)
        assert len(grants) == 2
        first_id, second_id = str(grants[0]["id"]), str(grants[1]["id"])

        other_session = login_oauth_account(client, email="other@example.com")
        other_pair = issue_oauth_tokens(client, client_id=client_id, state="state-other")
        assert other_session and owner_session

        _use_session(client, owner_session)
        listed = client.get(CONNECTIONS_PATH)
        assert listed.status_code == 200, listed.text
        assert "no-store" in listed.headers["cache-control"]
        assert listed.headers["referrer-policy"] == "no-referrer"
        payload = listed.json()
        assert set(payload) == {"connections"}
        assert {item["grant_id"] for item in payload["connections"]} == {first_id, second_id}
        for item in payload["connections"]:
            assert set(item) == {"grant_id", "client_name", "created_at", "expires_at", "last_used_at"}
            assert item["client_name"] == "Claude Desktop"
            assert datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).tzinfo is not None
            assert datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")).tzinfo is not None
            assert datetime.fromisoformat(item["last_used_at"].replace("Z", "+00:00")).tzinfo is not None

        # GET same-origin fetch có thể không gửi Origin; nếu có thì phải hợp lệ.
        assert client.get(CONNECTIONS_PATH, headers={"Origin": OAUTH_TEST_ORIGIN}).status_code == 200
        bad_get_origin = client.get(CONNECTIONS_PATH, headers={"Origin": "https://evil.example"})
        assert bad_get_origin.status_code == 403
        assert bad_get_origin.json()["detail"] == "origin_khong_hop_le"
        bearer_with_cookie = client.get(
            CONNECTIONS_PATH,
            headers={"Authorization": f"Bearer {owner_first.access_token}"},
        )
        assert bearer_with_cookie.status_code == 403
        client.cookies.clear()
        bearer_only = client.get(
            CONNECTIONS_PATH,
            headers={"Authorization": f"Bearer {owner_first.access_token}"},
        )
        assert bearer_only.status_code == 403

        # Mutation: thiếu cookie 401, thiếu/sai Origin hoặc kèm Authorization đều 403.
        assert client.delete(f"{CONNECTIONS_PATH}/{first_id}", headers={"Origin": OAUTH_TEST_ORIGIN}).status_code == 401
        _use_session(client, owner_session)
        assert client.delete(f"{CONNECTIONS_PATH}/{first_id}").status_code == 403
        assert (
            client.delete(f"{CONNECTIONS_PATH}/{first_id}", headers={"Origin": "https://evil.example"}).status_code
            == 403
        )
        bearer_delete = client.delete(
            f"{CONNECTIONS_PATH}/{first_id}",
            headers={"Origin": OAUTH_TEST_ORIGIN, "Authorization": f"Bearer {owner_first.access_token}"},
        )
        assert bearer_delete.status_code == 403

        # Tài khoản khác không thu hồi được grant của chủ sở hữu.
        _use_session(client, other_session)
        foreign = client.delete(f"{CONNECTIONS_PATH}/{first_id}", headers={"Origin": OAUTH_TEST_ORIGIN})
        missing = client.delete(f"{CONNECTIONS_PATH}/999999", headers={"Origin": OAUTH_TEST_ORIGIN})
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json() == missing.json()
        assert _mcp_initialize(client, owner_first.access_token).status_code == 200

        _use_session(client, owner_session)
        revoked = client.delete(f"{CONNECTIONS_PATH}/{first_id}", headers={"Origin": OAUTH_TEST_ORIGIN})
        assert revoked.status_code == 204, revoked.text
        assert revoked.content == b""
        assert "no-store" in revoked.headers["cache-control"]
        remaining = client.get(CONNECTIONS_PATH)
        assert remaining.status_code == 200
        assert [item["grant_id"] for item in remaining.json()["connections"]] == [second_id]
        assert _mcp_initialize(client, owner_first.access_token).status_code == 401
        assert _mcp_initialize(client, owner_second.access_token).status_code == 200
        assert _mcp_initialize(client, other_pair.access_token).status_code == 200

        for bad_id in ("khong-phai-so", "0", str(2**63), "1" * 5000):
            invalid_id = client.delete(f"{CONNECTIONS_PATH}/{bad_id}", headers={"Origin": OAUTH_TEST_ORIGIN})
            assert invalid_id.status_code == 404, bad_id[:32]
            assert invalid_id.json() == missing.json()


def test_revoking_grant_invalidates_all_token_generations_and_unused_code_without_touching_sibling_grant(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client, client_name="Claude")
        owner_session = login_oauth_account(client, email="revoke-owner@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-tokens")
        rotated = refresh_oauth_token(client, pair.refresh_token, client_id=client_id)
        keep_flow = issue_authorization_code(client, client_id=client_id, state="state-keep")
        revoke_flow = issue_authorization_code(client, client_id=client_id, state="state-revoke-code")
        grants = oauth_grant_rows(test_database_url)
        assert len(grants) == 3
        token_grant_id, keep_grant_id, code_grant_id = (str(grant["id"]) for grant in grants)

        _use_session(client, owner_session)
        assert (
            client.delete(f"{CONNECTIONS_PATH}/{token_grant_id}", headers={"Origin": OAUTH_TEST_ORIGIN}).status_code
            == 204
        )
        assert _mcp_initialize(client, pair.access_token).status_code == 401
        assert _mcp_initialize(client, rotated.access_token).status_code == 401
        revoked_refresh = post_token_form(
            client,
            _refresh_request(client_id, rotated.refresh_token),
        )
        assert revoked_refresh.status_code == 400
        assert revoked_refresh.json()["error"] == "invalid_grant"
        token_rows = oauth_token_rows(test_database_url)
        assert len(token_rows) == 2
        assert all(row["revoked_at"] is not None for row in token_rows)

        # Code chưa đổi của grant bị thu hồi bị vô hiệu; grant cùng client còn hoạt động bình thường.
        assert (
            client.delete(f"{CONNECTIONS_PATH}/{code_grant_id}", headers={"Origin": OAUTH_TEST_ORIGIN}).status_code
            == 204
        )
        code_row = next(row for row in oauth_code_rows(test_database_url) if row["grant_id"] == int(code_grant_id))
        assert code_row["used_at"] == fake_clock.now()
        rejected_exchange = post_token_form(client, _exchange_code_request(client_id, revoke_flow))
        assert rejected_exchange.status_code == 400
        assert rejected_exchange.json()["error"] == "invalid_grant"

        sibling_pair = exchange_authorization_code(client, keep_flow, client_id=client_id)
        assert _mcp_initialize(client, sibling_pair.access_token).status_code == 200
        grant_by_id = {str(grant["id"]): grant for grant in oauth_grant_rows(test_database_url)}
        assert grant_by_id[token_grant_id]["revoked_at"] == fake_clock.now()
        assert grant_by_id[code_grant_id]["revoked_at"] == fake_clock.now()
        assert grant_by_id[keep_grant_id]["revoked_at"] is None


def test_real_password_change_revokes_all_oauth_artifacts_and_bound_consent_but_login_rehash_does_not(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client, client_name="Claude")
        other = _provision_account_oauth(client, client_id=client_id, email="other@example.com", prefix="other")
        owner = _provision_account_oauth(
            client,
            client_id=client_id,
            email="owner-password@example.com",
            prefix="owner",
        )
        owner_id = _account_id(test_database_url, "owner-password@example.com")
        other_id = _account_id(test_database_url, "other@example.com")

        # Rehash mật khẩu ngầm khi đăng nhập không được thu hồi kết nối OAuth hay consent đang sống.
        light_hash = PasswordHasher(Argon2PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)).hash(
            PASSWORD_VALUE
        )
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "UPDATE accounts SET password_hash = %s WHERE lower(email) = 'owner-password@example.com'",
                (light_hash,),
            )
        client.cookies.clear()
        relogin = client.post(
            "/api/auth/login",
            json={"email": "owner-password@example.com", "password": PASSWORD_VALUE},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert relogin.status_code == 200, relogin.text
        assert _scalar(
            test_database_url,
            "SELECT password_hash FROM accounts WHERE lower(email) = 'owner-password@example.com'",
        ) != light_hash
        assert _mcp_initialize(client, owner.access_token).status_code == 200

        # Consent gắn với đúng phiên hiện tại (sau lần đăng nhập rehash) để quan sát vô hiệu sau đổi mật khẩu.
        current_session = client.cookies.get("tlc_session")
        assert current_session and current_session != owner.session_token
        consent_request_id, _ = _bind_consent(client, client_id=client_id, state="state-current-consent")
        assert consent_details(client, consent_request_id).status_code == 200

        changed = client.post(
            "/api/auth/password",
            json={"old_password": PASSWORD_VALUE, "new_password": NEW_PASSWORD},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert changed.status_code == 204, changed.text
        assert client.get("/api/auth/me").status_code == 200

        consent_rows = oauth_consent_rows(test_database_url)
        consent_account_ids = {row["account_id"] for row in consent_rows}
        assert consent_account_ids >= {owner_id, other_id}
        assert all(row["used_at"] == fake_clock.now() for row in consent_rows if row["account_id"] == owner_id)
        other_pending = next(
            row
            for row in consent_rows
            if row["request_id_hash"] == hashlib.sha256(other.consent_request_id.encode()).hexdigest()
        )
        assert other_pending["account_id"] == other_id
        assert other_pending["used_at"] is None
        owner_grants = [row for row in oauth_grant_rows(test_database_url) if row["account_id"] == owner_id]
        assert owner_grants and all(row["revoked_at"] == fake_clock.now() for row in owner_grants)
        owner_grant_ids = {row["id"] for row in owner_grants}
        assert all(
            row["revoked_at"] == fake_clock.now()
            for row in oauth_token_rows(test_database_url)
            if row["grant_id"] in owner_grant_ids
        )
        assert all(
            row["used_at"] == fake_clock.now()
            for row in oauth_code_rows(test_database_url)
            if row["account_id"] == owner_id
        )
        assert _mcp_initialize(client, owner.access_token).status_code == 401
        refresh_after_change = post_token_form(client, _refresh_request(client_id, owner.refresh_token))
        assert refresh_after_change.status_code == 400
        assert refresh_after_change.json()["error"] == "invalid_grant"
        assert post_token_form(client, _exchange_code_request(client_id, owner)).status_code == 400
        consent_after_change = consent_details(client, consent_request_id)
        assert consent_after_change.status_code == 410

        # Tài khoản khác không bị ảnh hưởng bởi đổi mật khẩu của owner.
        other_grants = [row for row in oauth_grant_rows(test_database_url) if row["account_id"] == other_id]
        assert other_grants and all(row["revoked_at"] is None for row in other_grants)
        assert _mcp_initialize(client, other.access_token).status_code == 200
        _use_session(client, other.session_token)
        assert consent_details(client, other.consent_request_id).status_code == 200

        # Xác nhận owner đổi mật khẩu thật: mật khẩu cũ hỏng, mật khẩu mới đăng nhập được.
        client.cookies.clear()
        assert client.post(
            "/api/auth/login",
            json={"email": "owner-password@example.com", "password": PASSWORD_VALUE},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        ).status_code == 401
        assert client.post(
            "/api/auth/login",
            json={"email": "owner-password@example.com", "password": NEW_PASSWORD},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        ).status_code == 200


def test_admin_password_reset_revokes_all_oauth_artifacts_and_bound_consent(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client, client_name="Claude")
        target = _provision_account_oauth(client, client_id=client_id, email="reset-target@example.com", prefix="reset")
        target_id = _account_id(test_database_url, "reset-target@example.com")
        _create_admin_session(client, test_database_url)

        reset = client.post(
            f"/api/admin/accounts/{target_id}/password",
            json={"password": NEW_PASSWORD},
            headers=WRITE_HEADERS,
        )
        assert reset.status_code == 200, reset.text
        assert all(row["revoked_at"] == fake_clock.now() for row in oauth_grant_rows(test_database_url))
        assert all(row["revoked_at"] == fake_clock.now() for row in oauth_token_rows(test_database_url))
        assert all(row["used_at"] == fake_clock.now() for row in oauth_code_rows(test_database_url))
        assert all(row["used_at"] == fake_clock.now() for row in oauth_consent_rows(test_database_url))
        assert (
            _scalar(
                test_database_url,
                "SELECT count(*) FROM sessions "
                "WHERE account_id = %s AND scope = 'user' AND revoked_at IS NULL",
                (target_id,),
            )
            == 0
        )
        assert _mcp_initialize(client, target.access_token).status_code == 401
        refresh_after_reset = post_token_form(client, _refresh_request(client_id, target.refresh_token))
        assert refresh_after_reset.status_code == 400
        assert refresh_after_reset.json()["error"] == "invalid_grant"
        assert post_token_form(client, _exchange_code_request(client_id, target)).status_code == 400

        client.cookies.clear()
        assert client.post(
            "/api/auth/login",
            json={"email": "reset-target@example.com", "password": PASSWORD_VALUE},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        ).status_code == 401
        assert client.post(
            "/api/auth/login",
            json={"email": "reset-target@example.com", "password": NEW_PASSWORD},
            headers={"Origin": OAUTH_TEST_ORIGIN},
        ).status_code == 200


def test_admin_lock_revokes_oauth_and_unlock_does_not_resurrect_grants_codes_or_bound_consent(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client, client_name="Claude")
        target = _provision_account_oauth(client, client_id=client_id, email="lock-target@example.com", prefix="lock")
        target_id = _account_id(test_database_url, "lock-target@example.com")
        _create_admin_session(client, test_database_url)

        locked = client.post(
            f"/api/admin/accounts/{target_id}/lock",
            json={"locked": True},
            headers=WRITE_HEADERS,
        )
        assert locked.status_code == 200, locked.text
        assert all(row["revoked_at"] == fake_clock.now() for row in oauth_grant_rows(test_database_url))
        assert all(row["revoked_at"] == fake_clock.now() for row in oauth_token_rows(test_database_url))
        assert all(row["used_at"] == fake_clock.now() for row in oauth_code_rows(test_database_url))
        assert all(row["used_at"] == fake_clock.now() for row in oauth_consent_rows(test_database_url))
        assert _mcp_initialize(client, target.access_token).status_code == 401

        unlocked = client.post(
            f"/api/admin/accounts/{target_id}/lock",
            json={"locked": False},
            headers=WRITE_HEADERS,
        )
        assert unlocked.status_code == 200, unlocked.text
        # Phiên user cũ sống lại sau mở khoá nhưng quyền OAuth và consent đã bị tiêu thụ thì không.
        _use_session(client, target.session_token)
        assert client.get("/api/auth/me").status_code == 200
        assert consent_details(client, target.consent_request_id).status_code == 410
        assert _mcp_initialize(client, target.access_token).status_code == 401
        refresh_after_unlock = post_token_form(client, _refresh_request(client_id, target.refresh_token))
        assert refresh_after_unlock.status_code == 400
        assert refresh_after_unlock.json()["error"] == "invalid_grant"
        assert post_token_form(client, _exchange_code_request(client_id, target)).status_code == 400


def test_concurrent_refresh_vs_password_change_leaves_no_valid_oauth_credentials(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    setup_app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(setup_app) as client:
        client_id = register_oauth_client(client)
        session_token = login_oauth_account(client, email="race-password@example.com")
        pair = issue_oauth_tokens(client, client_id=client_id, state="state-race-password")

    refresh_body = urlencode(_refresh_request(client_id, pair.refresh_token)).encode("utf-8")
    password_headers = {"Origin": OAUTH_TEST_ORIGIN, "Cookie": f"tlc_session={session_token}"}

    async def scenario() -> tuple[httpx.Response, httpx.Response, list[int]]:
        app = make_oauth_app(test_database_url, clock=fake_clock)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=OAUTH_ISSUER) as client:
                refresh_response, password_response = await asyncio.gather(
                    client.post("/oauth/token", content=refresh_body, headers=OAUTH_FORM_HEADERS),
                    client.post(
                        "/api/auth/password",
                        json={"old_password": PASSWORD_VALUE, "new_password": NEW_PASSWORD},
                        headers=password_headers,
                    ),
                )
                token_checks: list[int] = [
                    (
                        await client.post(
                            "/mcp",
                            headers=oauth_mcp_headers(pair.access_token),
                            json=INITIALIZE_BODY,
                        )
                    ).status_code
                ]
                if refresh_response.status_code == 200:
                    rotated = refresh_response.json()
                    token_checks.append(
                        (
                            await client.post(
                                "/mcp",
                                headers=oauth_mcp_headers(rotated["access_token"]),
                                json=INITIALIZE_BODY,
                            )
                        ).status_code
                    )
                    rotated_refresh = await client.post(
                        "/oauth/token",
                        content=urlencode(_refresh_request(client_id, rotated["refresh_token"])).encode("utf-8"),
                        headers=OAUTH_FORM_HEADERS,
                    )
                    token_checks.append(rotated_refresh.status_code)
                return refresh_response, password_response, token_checks

    refresh_response, password_response, token_checks = asyncio.run(scenario())
    assert password_response.status_code == 204, password_response.text
    assert refresh_response.status_code in {200, 400}
    if refresh_response.status_code == 400:
        assert refresh_response.json()["error"] == "invalid_grant"
    assert 200 not in token_checks
    grants = oauth_grant_rows(test_database_url)
    assert grants and all(grant["revoked_at"] == fake_clock.now() for grant in grants)
    tokens = oauth_token_rows(test_database_url)
    assert tokens and all(row["revoked_at"] is not None for row in tokens)


def test_concurrent_code_exchange_vs_admin_lock_and_unlock_leaves_no_valid_oauth_credentials(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    setup_app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(setup_app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="race-lock@example.com")
        flow = issue_authorization_code(client, client_id=client_id, state="state-race-lock")
        target_id = _account_id(test_database_url, "race-lock@example.com")
        admin_token = _create_admin_session(client, test_database_url)

    exchange_body = urlencode(
        {
            "grant_type": "authorization_code",
            "code": flow.code,
            "redirect_uri": flow.redirect_uri,
            "client_id": client_id,
            "code_verifier": flow.code_verifier,
            "resource": OAUTH_RESOURCE,
        }
    ).encode("utf-8")
    admin_headers = {
        "Origin": OAUTH_TEST_ORIGIN,
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": f"tlc_admin={admin_token}",
    }

    async def scenario() -> tuple[httpx.Response, httpx.Response, httpx.Response, httpx.Response, list[int]]:
        app = make_oauth_app(test_database_url, clock=fake_clock)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=OAUTH_ISSUER) as client:
                token_response, lock_response = await asyncio.gather(
                    client.post("/oauth/token", content=exchange_body, headers=OAUTH_FORM_HEADERS),
                    client.post(
                        f"/api/admin/accounts/{target_id}/lock",
                        json={"locked": True},
                        headers=admin_headers,
                    ),
                )
                unlock_response = await client.post(
                    f"/api/admin/accounts/{target_id}/lock",
                    json={"locked": False},
                    headers=admin_headers,
                )
                retry_exchange = await client.post("/oauth/token", content=exchange_body, headers=OAUTH_FORM_HEADERS)
                token_checks: list[int] = []
                if token_response.status_code == 200:
                    tokens = token_response.json()
                    token_checks.append(
                        (
                            await client.post(
                                "/mcp",
                                headers=oauth_mcp_headers(tokens["access_token"]),
                                json=INITIALIZE_BODY,
                            )
                        ).status_code
                    )
                    rotated_refresh = await client.post(
                        "/oauth/token",
                        content=urlencode(_refresh_request(client_id, tokens["refresh_token"])).encode("utf-8"),
                        headers=OAUTH_FORM_HEADERS,
                    )
                    token_checks.append(rotated_refresh.status_code)
                return token_response, lock_response, unlock_response, retry_exchange, token_checks

    token_response, lock_response, unlock_response, retry_exchange, token_checks = asyncio.run(scenario())
    assert lock_response.status_code == 200, lock_response.text
    assert unlock_response.status_code == 200, unlock_response.text
    assert token_response.status_code in {200, 400}
    if token_response.status_code == 400:
        assert token_response.json()["error"] == "invalid_grant"
    assert retry_exchange.status_code == 400
    assert retry_exchange.json()["error"] == "invalid_grant"
    assert 200 not in token_checks
    grants = oauth_grant_rows(test_database_url)
    assert grants and all(grant["revoked_at"] == fake_clock.now() for grant in grants)
    assert all(row["used_at"] is not None for row in oauth_code_rows(test_database_url))
    tokens = oauth_token_rows(test_database_url)
    if token_response.status_code == 200:
        assert tokens and all(row["revoked_at"] is not None for row in tokens)
    else:
        assert tokens == []
