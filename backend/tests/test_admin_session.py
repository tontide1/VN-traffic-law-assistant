"""Hợp đồng phiên quản trị `/api/admin/session` và dependency admin (P5-01)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated

import psycopg
import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.api.admin_deps import require_admin_write
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter
from traffic_law_chatbot.security.sessions import generate_session_token, hash_session_token

SESSION = "/api/admin/session"
LOGIN = "/api/auth/login"
REGISTER = "/api/auth/register"
ME = "/api/auth/me"
PROBE_WRITE = "/api/admin/_probe-write"
ADMIN_EMAIL = "quantri@example.com"
PASSWORD_VALUE = "matkhau123"
RATE_LIMITED_BODY = {"detail": "Quá nhiều yêu cầu, thử lại sau.", "code": "qua_nhieu_yeu_cau"}
X_REQUESTED_WITH = {"X-Requested-With": "XMLHttpRequest"}

# Route ghi dùng thử chỉ tồn tại trong test để kiểm tra trực tiếp `require_admin_write`.
_probe_router = APIRouter(prefix="/api/admin", tags=["admin-probe"])


@_probe_router.post("/_probe-write")
async def _probe_write(account: Annotated[Account, Depends(require_admin_write)]) -> dict[str, str]:
    return {"email": account.email}


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Router admin đã wire trong `create_app`; chỉ gắn thêm route probe dùng thử của test.
    app.include_router(_probe_router)
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client


def _register(client: TestClient, email: str = ADMIN_EMAIL) -> None:
    response = client.post(REGISTER, json={"email": email, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text


def _execute(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(query, params)


def _scalar(test_database_url: str, query: str, params: tuple[object, ...] = ()):
    with psycopg.connect(test_database_url) as conn:
        return conn.execute(query, params).fetchone()[0]


def _make_account(client: TestClient, test_database_url: str, email: str, role: str) -> None:
    _register(client, email)
    _execute(test_database_url, "UPDATE accounts SET role = %s WHERE email = %s", (role, email))
    client.cookies.clear()


def _admin_login(client: TestClient, email: str = ADMIN_EMAIL, password: str = PASSWORD_VALUE, **kwargs):
    return client.post(SESSION, json={"email": email, "password": password}, **kwargs)


def _set_cookie_header(response) -> str:
    return response.headers.get("set-cookie", "")


def _use_token(client: TestClient, name: str, token: str) -> None:
    client.cookies.clear()
    client.cookies.set(name, token)


@pytest.mark.parametrize("role", ["admin", "super_admin"])
def test_admin_login_returns_session_cookie_and_stores_admin_scope(
    client: TestClient, app: FastAPI, test_database_url: str, fake_clock: FakeClock, role: str
) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, role)

    response = _admin_login(client)
    assert response.status_code == 200, response.text
    assert response.json() == {"email": ADMIN_EMAIL, "is_admin": True, "role": role}

    cookie = _set_cookie_header(response)
    assert cookie.startswith("tlc_admin=")
    assert "Path=/api/admin" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=28800" in cookie
    assert ("Secure" in cookie) is app.state.settings.cookie_secure

    token = response.cookies.get("tlc_admin")
    assert token
    with psycopg.connect(test_database_url) as conn:
        stored_hash, scope, expires_at = conn.execute(
            "SELECT token_hash, scope, expires_at FROM sessions WHERE scope = 'admin'"
        ).fetchone()
    assert stored_hash == hashlib.sha256(token.encode()).hexdigest()
    assert stored_hash != token
    assert scope == "admin"
    assert expires_at == fake_clock.now() + timedelta(hours=8)

    current = client.get(SESSION)
    assert current.status_code == 200
    assert current.json() == {"email": ADMIN_EMAIL, "is_admin": True, "role": role}


def test_admin_cookie_is_secure_when_cookie_secure_enabled(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    secure_app = create_app(
        settings=Settings(database_url=test_database_url, cookie_secure=True),
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
    )
    with TestClient(
        secure_app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}
    ) as secure_client:
        _make_account(secure_client, test_database_url, ADMIN_EMAIL, "admin")
        response = _admin_login(secure_client)
    assert response.status_code == 200, response.text
    assert "Secure" in _set_cookie_header(response)


def test_admin_login_rejects_non_admin_without_cookie_or_admin_session(
    client: TestClient, test_database_url: str
) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "user")

    response = _admin_login(client)
    assert response.status_code == 403
    assert response.json()["detail"] == "Chỉ admin được truy cập"
    assert "tlc_admin" not in _set_cookie_header(response)
    assert _scalar(test_database_url, "SELECT count(*) FROM sessions WHERE scope = 'admin'") == 0
    assert client.get(SESSION).status_code == 401


@pytest.mark.parametrize(
    ("email", "password"),
    [(ADMIN_EMAIL, "sai-mat-khau"), ("khong-ton-tai@example.com", PASSWORD_VALUE)],
)
def test_admin_login_bad_credentials_return_same_401(
    client: TestClient, test_database_url: str, email: str, password: str
) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")

    response = _admin_login(client, email, password)
    assert response.status_code == 401
    assert response.json()["detail"] == "Sai email hoặc mật khẩu"
    assert "tlc_admin" not in _set_cookie_header(response)


def test_admin_login_locked_account_returns_403(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    _execute(test_database_url, "UPDATE accounts SET locked = true")

    response = _admin_login(client)
    assert response.status_code == 403
    assert response.json()["detail"] == "Tài khoản đã bị khoá"
    assert "tlc_admin" not in _set_cookie_header(response)


def test_admin_login_bad_origin_returns_403(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")

    response = _admin_login(client, headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert response.json()["detail"] == "origin_khong_hop_le"
    assert _scalar(test_database_url, "SELECT count(*) FROM sessions WHERE scope = 'admin'") == 0


def test_get_session_without_cookie_401_and_clears_admin_cookie(client: TestClient) -> None:
    response = client.get(SESSION)
    assert response.status_code == 401
    assert response.json()["detail"] == "Chưa đăng nhập"
    cookie = _set_cookie_header(response)
    assert "tlc_admin=" in cookie
    assert "Max-Age=0" in cookie
    assert "Path=/api/admin" in cookie


def test_delete_session_without_login_is_204(client: TestClient) -> None:
    assert client.delete(SESSION, headers=X_REQUESTED_WITH).status_code == 204


def test_get_session_reflects_role_changes_from_db_immediately(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    assert _admin_login(client).status_code == 200

    _execute(test_database_url, "UPDATE accounts SET role = 'user'")
    demoted = client.get(SESSION)
    assert demoted.status_code == 403
    assert demoted.json()["detail"] == "Chỉ admin được truy cập"

    _execute(test_database_url, "UPDATE accounts SET role = 'super_admin'")
    promoted = client.get(SESSION)
    assert promoted.status_code == 200
    assert promoted.json()["role"] == "super_admin"


def test_get_session_locked_account_returns_403(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    assert _admin_login(client).status_code == 200

    _execute(test_database_url, "UPDATE accounts SET locked = true")
    response = client.get(SESSION)
    assert response.status_code == 403
    assert response.json()["detail"] == "Tài khoản đã bị khoá"


def test_session_scopes_are_isolated_both_ways(client: TestClient, test_database_url: str) -> None:
    _register(client)
    user_token = client.cookies.get("tlc_session")
    assert user_token
    _execute(test_database_url, "UPDATE accounts SET role = 'admin'")
    # Token user của chính tài khoản admin vẫn không mở được route admin.
    _use_token(client, "tlc_session", user_token)
    assert client.get(SESSION).status_code == 401

    client.cookies.clear()
    admin_token = _admin_login(client).cookies.get("tlc_admin")
    assert admin_token
    # Control: token admin đúng tên cookie thì vào được.
    _use_token(client, "tlc_admin", admin_token)
    assert client.get(SESSION).status_code == 200
    # Token admin đội lốt cookie user không mở được `/api/auth/me`.
    _use_token(client, "tlc_session", admin_token)
    assert client.get(ME).status_code == 401

    # Token tự tạo với scope admin trong DB cũng không được dùng làm phiên user.
    manual_token = generate_session_token()
    account_id = _scalar(test_database_url, "SELECT id FROM accounts")
    _execute(
        test_database_url,
        """
        INSERT INTO sessions (account_id, token_hash, scope, expires_at)
        VALUES (%s, %s, 'admin', now() + interval '1 day')
        """,
        (account_id, hash_session_token(manual_token)),
    )
    _use_token(client, "tlc_session", manual_token)
    assert client.get(ME).status_code == 401


def test_admin_session_expires_by_fake_clock(client: TestClient, test_database_url: str, fake_clock: FakeClock) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    assert _admin_login(client).status_code == 200
    assert client.get(SESSION).status_code == 200

    fake_clock.advance(hours=8, seconds=1)
    response = client.get(SESSION)
    assert response.status_code == 401
    assert response.json()["detail"] == "Chưa đăng nhập"
    assert "Max-Age=0" in _set_cookie_header(response)


def test_delete_session_revokes_is_idempotent_and_respects_origin(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    token = _admin_login(client).cookies.get("tlc_admin")
    assert token

    rejected = client.delete(SESSION, headers={"Origin": "http://evil.example"})
    assert rejected.status_code == 403
    missing_header = client.delete(SESSION)
    assert missing_header.status_code == 403
    assert missing_header.json()["detail"] == "Thiếu header X-Requested-With: XMLHttpRequest"
    assert client.get(SESSION).status_code == 200

    response = client.delete(SESSION, headers=X_REQUESTED_WITH)
    assert response.status_code == 204
    cookie = _set_cookie_header(response)
    assert "tlc_admin=" in cookie
    assert "Max-Age=0" in cookie
    assert "Path=/api/admin" in cookie
    assert (
        _scalar(
            test_database_url,
            "SELECT revoked_at IS NOT NULL FROM sessions WHERE token_hash = %s",
            (hash_session_token(token),),
        )
        is True
    )
    assert client.get(SESSION).status_code == 401
    assert client.delete(SESSION, headers=X_REQUESTED_WITH).status_code == 204


def test_admin_login_rate_limit_is_shared_with_user_login(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")

    for _ in range(4):
        assert client.post(LOGIN, json={"email": ADMIN_EMAIL, "password": "sai-mat-khau"}).status_code == 401
    assert _admin_login(client, password="sai-mat-khau").status_code == 401

    blocked = client.post(LOGIN, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY
    assert _admin_login(client).status_code == 429


def test_successful_admin_login_resets_pair_counter(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")

    for _ in range(4):
        assert _admin_login(client, password="sai-mat-khau").status_code == 401
    assert _admin_login(client).status_code == 200
    client.cookies.clear()
    for _ in range(5):
        assert _admin_login(client, password="sai-mat-khau").status_code == 401
    blocked = _admin_login(client, password="sai-mat-khau")
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY


def test_require_admin_write_probe_enforces_csrf_origin_and_fresh_role(
    client: TestClient, test_database_url: str
) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    assert _admin_login(client).status_code == 200

    missing_header = client.post(PROBE_WRITE)
    assert missing_header.status_code == 403
    assert missing_header.json()["detail"] == "Thiếu header X-Requested-With: XMLHttpRequest"

    allowed = client.post(PROBE_WRITE, headers=X_REQUESTED_WITH)
    assert allowed.status_code == 200
    assert allowed.json() == {"email": ADMIN_EMAIL}

    bad_origin = client.post(
        PROBE_WRITE,
        headers={**X_REQUESTED_WITH, "Origin": "http://evil.example"},
    )
    assert bad_origin.status_code == 403
    assert bad_origin.json()["detail"] == "origin_khong_hop_le"

    _execute(test_database_url, "UPDATE accounts SET role = 'user'")
    demoted = client.post(PROBE_WRITE, headers=X_REQUESTED_WITH)
    assert demoted.status_code == 403
    assert demoted.json()["detail"] == "Chỉ admin được truy cập"

    client.cookies.clear()
    unauthenticated = client.post(PROBE_WRITE, headers=X_REQUESTED_WITH)
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["detail"] == "Chưa đăng nhập"


def test_write_with_admin_cookie_but_no_origin_or_referer_returns_403(
    client: TestClient, test_database_url: str
) -> None:
    # Vòng 2: cookie `tlc_admin` cũng là credential CSRF phải bảo vệ như `tlc_session`;
    # trước đây chỉ kiểm cookie user nên request ghi thiếu Origin/Referer lọt qua.
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    assert _admin_login(client).status_code == 200

    # Đối chứng: Origin hợp lệ mặc định của fixture thì qua được.
    assert client.post(PROBE_WRITE, headers=X_REQUESTED_WITH).status_code == 200

    rejected = client.post(PROBE_WRITE, headers={**X_REQUESTED_WITH, "Origin": "", "Referer": ""})
    assert rejected.status_code == 403
    assert rejected.json()["detail"] == "origin_khong_hop_le"
