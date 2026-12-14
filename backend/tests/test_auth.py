"""Hợp đồng `/api/auth/*`: đăng ký, đăng nhập, phiên, hồ sơ, mật khẩu (P4-01)."""

from __future__ import annotations

import hashlib
from datetime import datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.support import FakeClock
from traffic_law_chatbot.security.sessions import generate_session_token, hash_session_token

REGISTER = "/api/auth/register"
LOGIN = "/api/auth/login"
LOGOUT = "/api/auth/logout"
ME = "/api/auth/me"
PASSWORD = "/api/auth/password"
EMAIL = "a@example.com"
PASSWORD_VALUE = "matkhau123"
RATE_LIMITED_BODY = {"detail": "Quá nhiều yêu cầu, thử lại sau.", "code": "qua_nhieu_yeu_cau"}
ACCOUNT_FIELDS = {"email", "is_admin", "role", "display_name", "created_at"}


def _register(
    client: TestClient,
    email: str = EMAIL,
    password: str = PASSWORD_VALUE,
    *,
    headers: dict[str, str] | None = None,
):
    return client.post(REGISTER, json={"email": email, "password": password}, headers=headers)


def _login(
    client: TestClient,
    email: str = EMAIL,
    password: str = PASSWORD_VALUE,
    *,
    headers: dict[str, str] | None = None,
):
    return client.post(LOGIN, json={"email": email, "password": password}, headers=headers)


def _use_token(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set("tlc_session", token)


def _scalar(database_url: str, query: str, params: tuple[object, ...] = ()):
    with psycopg.connect(database_url) as conn:
        return conn.execute(query, params).fetchone()[0]


def test_register_returns_account_cookie_and_hashed_session(client: TestClient, test_database_url: str) -> None:
    response = _register(client, "  A@Example.COM ")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == ACCOUNT_FIELDS
    assert body["email"] == "a@example.com"
    assert body["is_admin"] is False
    assert body["role"] == "user"
    assert body["display_name"] is None
    assert datetime.fromisoformat(body["created_at"].replace("Z", "+00:00")).tzinfo is not None

    cookie = response.headers["set-cookie"]
    assert cookie.startswith("tlc_session=")
    assert "Path=/" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie
    assert "Secure" not in cookie

    token = response.cookies.get("tlc_session")
    assert token
    with psycopg.connect(test_database_url) as conn:
        stored_hash, scope = conn.execute("SELECT token_hash, scope FROM sessions").fetchone()
    assert stored_hash == hashlib.sha256(token.encode()).hexdigest()
    assert stored_hash != token
    assert scope == "user"
    stored_password = _scalar(test_database_url, "SELECT password_hash FROM accounts")
    assert stored_password.startswith("$argon2id$")
    assert PASSWORD_VALUE not in stored_password


def test_register_duplicate_email_case_insensitive(client: TestClient) -> None:
    assert _register(client, "A@Example.com").status_code == 200
    response = _register(client, "a@example.com")
    assert response.status_code == 409
    assert response.json()["detail"] == "Email đã được đăng ký"


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("khong-phai-email", PASSWORD_VALUE),
        (EMAIL, "ngan"),
        (EMAIL, "x" * 129),
    ],
)
def test_register_validation_returns_422(client: TestClient, email: str, password: str) -> None:
    assert _register(client, email, password).status_code == 422


def test_register_rate_limit_per_ip(client: TestClient) -> None:
    for index in range(10):
        assert _register(client, f"user{index}@example.com").status_code == 200
    response = _register(client, "user10@example.com")
    assert response.status_code == 429
    assert response.json() == RATE_LIMITED_BODY


def test_login_returns_new_session(client: TestClient) -> None:
    assert _register(client).status_code == 200
    first_token = client.cookies.get("tlc_session")
    assert client.post(LOGOUT).status_code == 204
    response = _login(client)
    assert response.status_code == 200, response.text
    assert response.json()["email"] == EMAIL
    assert client.cookies.get("tlc_session") != first_token
    assert client.get(ME).status_code == 200


@pytest.mark.parametrize(
    ("email", "password", "detail"),
    [
        (EMAIL, "sai-mat-khau", "Sai email hoặc mật khẩu"),
        ("khong-ton-tai@example.com", PASSWORD_VALUE, "Sai email hoặc mật khẩu"),
    ],
)
def test_login_rejects_bad_credentials(client: TestClient, email: str, password: str, detail: str) -> None:
    assert _register(client).status_code == 200
    client.cookies.clear()
    response = _login(client, email, password)
    assert response.status_code == 401
    assert response.json()["detail"] == detail


def test_login_locked_account_returns_403(client: TestClient, test_database_url: str) -> None:
    assert _register(client).status_code == 200
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE accounts SET locked = true")
    client.cookies.clear()
    response = _login(client)
    assert response.status_code == 403
    assert response.json()["detail"] == "Tài khoản đã bị khoá"


def test_login_pair_rate_limit_blocks_then_expires(client: TestClient, fake_clock: FakeClock) -> None:
    assert _register(client).status_code == 200
    client.cookies.clear()
    for _ in range(5):
        assert _login(client, password="sai-mat-khau").status_code == 401
    blocked = _login(client, password="sai-mat-khau")
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY
    # Kiểm ngưỡng trước khi verify: mật khẩu đúng vẫn bị chặn trong cửa sổ.
    assert _login(client).status_code == 429

    fake_clock.advance(minutes=15, seconds=1)
    assert _login(client).status_code == 200


def test_successful_login_resets_pair_counter(client: TestClient) -> None:
    assert _register(client).status_code == 200
    client.cookies.clear()
    for _ in range(4):
        assert _login(client, password="sai-mat-khau").status_code == 401
    assert _login(client).status_code == 200
    for _ in range(5):
        assert _login(client, password="sai-mat-khau").status_code == 401
    assert _login(client, password="sai-mat-khau").status_code == 429


def test_successful_login_releases_ip_reservation(client: TestClient) -> None:
    assert _register(client).status_code == 200
    client.cookies.clear()
    for index in range(19):
        assert _login(client, f"unknown{index}@example.com", "sai-mat-khau").status_code == 401
    assert _login(client).status_code == 200
    # Lượt thành công trả lại chỗ đã chiếm: còn đúng 1 suất sai trước khi chạm trần 20/giờ.
    assert _login(client, "unknown19@example.com", "sai-mat-khau").status_code == 401
    assert _login(client, "unknown20@example.com", "sai-mat-khau").status_code == 429


def test_login_ip_rate_limit_aggregates_across_emails(client: TestClient, fake_clock: FakeClock) -> None:
    for index in range(20):
        assert _login(client, f"unknown{index}@example.com", "sai-mat-khau").status_code == 401
    blocked = _login(client, "another@example.com", "sai-mat-khau")
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY

    fake_clock.advance(hours=1, seconds=1)
    assert _login(client, "another@example.com", "sai-mat-khau").status_code == 401


def test_me_missing_or_invalid_session_returns_401_and_clears_cookie(client: TestClient) -> None:
    response = client.get(ME)
    assert response.status_code == 401
    assert response.json()["detail"] == "Phiên đã hết hạn"
    assert "Max-Age=0" in response.headers["set-cookie"]

    _use_token(client, "token-khong-hop-le")
    response = client.get(ME)
    assert response.status_code == 401
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_me_expires_by_fake_clock(client: TestClient, fake_clock: FakeClock) -> None:
    assert _register(client).status_code == 200
    assert client.get(ME).status_code == 200
    fake_clock.advance(days=30, seconds=1)
    response = client.get(ME)
    assert response.status_code == 401
    assert response.json()["detail"] == "Phiên đã hết hạn"
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_login_deletes_expired_sessions(client: TestClient, fake_clock: FakeClock, test_database_url: str) -> None:
    assert _register(client).status_code == 200
    fake_clock.advance(days=31)
    assert _login(client).status_code == 200
    assert _scalar(test_database_url, "SELECT count(*) FROM sessions") == 1


def test_session_scope_user_is_required_for_me(client: TestClient, test_database_url: str) -> None:
    assert _register(client).status_code == 200
    account_id = _scalar(test_database_url, "SELECT id FROM accounts")
    admin_token = generate_session_token()
    with psycopg.connect(test_database_url) as conn:
        conn.execute(
            """
            INSERT INTO sessions (account_id, token_hash, scope, expires_at)
            VALUES (%s, %s, 'admin', now() + interval '1 day')
            """,
            (account_id, hash_session_token(admin_token)),
        )
    _use_token(client, admin_token)
    assert client.get(ME).status_code == 401


def test_locked_account_session_gets_403(client: TestClient, test_database_url: str) -> None:
    assert _register(client).status_code == 200
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE accounts SET locked = true")
    response = client.get(ME)
    assert response.status_code == 403
    assert response.json()["detail"] == "Tài khoản đã bị khoá"


def test_is_admin_is_derived_from_role(client: TestClient, test_database_url: str) -> None:
    assert _register(client).status_code == 200
    for role, expected in (("admin", True), ("super_admin", True), ("user", False)):
        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE accounts SET role = %s", (role,))
        body = client.get(ME).json()
        assert body["role"] == role
        assert body["is_admin"] is expected


def test_logout_is_idempotent_and_revokes_session(client: TestClient, test_database_url: str) -> None:
    assert client.post(LOGOUT).status_code == 204
    assert _register(client).status_code == 200
    response = client.post(LOGOUT)
    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert _scalar(test_database_url, "SELECT revoked_at IS NOT NULL FROM sessions") is True
    assert client.get(ME).status_code == 401
    assert client.post(LOGOUT).status_code == 204


def test_patch_display_name_updates_clears_and_validates(client: TestClient) -> None:
    assert _register(client).status_code == 200

    response = client.patch(ME, json={"display_name": "  Nguyễn Văn A  "})
    assert response.status_code == 200
    assert response.json()["display_name"] == "Nguyễn Văn A"

    assert client.patch(ME, json={"display_name": ""}).json()["display_name"] is None
    assert client.patch(ME, json={"display_name": None}).json()["display_name"] is None
    assert client.patch(ME, json={}).status_code == 422
    assert client.patch(ME, json={"display_name": "x" * 40}).status_code == 200
    assert client.patch(ME, json={"display_name": "x" * 41}).status_code == 422


def test_patch_display_name_requires_session(client: TestClient) -> None:
    assert client.patch(ME, json={"display_name": "A"}).status_code == 401


def test_change_password_rejects_wrong_old_and_invalid_new(client: TestClient) -> None:
    assert _register(client).status_code == 200
    response = client.post(PASSWORD, json={"old_password": "sai-mat-khau", "new_password": "matkhaumoi123"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Mật khẩu hiện tại không đúng"
    assert client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "ngan"}).status_code == 422
    assert client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "x" * 129}).status_code == 422

    client.cookies.clear()
    assert (
        client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "matkhaumoi123"}).status_code == 401
    )


def test_change_password_revokes_other_sessions_and_keeps_current(client: TestClient) -> None:
    assert _register(client).status_code == 200
    first_token = client.cookies.get("tlc_session")
    login_response = _login(client)
    assert login_response.status_code == 200
    second_token = login_response.cookies.get("tlc_session")
    assert first_token != second_token

    _use_token(client, second_token)
    response = client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "matkhaumoi123"})
    assert response.status_code == 204
    assert client.get(ME).status_code == 200

    _use_token(client, first_token)
    assert client.get(ME).status_code == 401
    assert _login(client, password=PASSWORD_VALUE).status_code == 401
    assert _login(client, password="matkhaumoi123").status_code == 200


def test_validation_error_does_not_echo_password_input(client: TestClient) -> None:
    short_secret = "bim4t"
    response = _register(client, password=short_secret)
    assert response.status_code == 422
    assert short_secret not in response.text
    assert response.json()["detail"][0]["loc"][-1] == "password"

    long_secret = "S3cret!" + "x" * 130
    response = _register(client, password=long_secret)
    assert response.status_code == 422
    assert long_secret not in response.text

    assert _register(client).status_code == 200
    changed = client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": short_secret})
    assert changed.status_code == 422
    assert PASSWORD_VALUE not in changed.text
    assert short_secret not in changed.text


def test_change_password_rate_limit_blocks_bruteforce_then_recovers(
    client: TestClient, fake_clock: FakeClock
) -> None:
    assert _register(client).status_code == 200
    for _ in range(5):
        response = client.post(PASSWORD, json={"old_password": "sai-mat-khau", "new_password": "matkhaumoi123"})
        assert response.status_code == 401
    blocked = client.post(PASSWORD, json={"old_password": "sai-mat-khau", "new_password": "matkhaumoi123"})
    assert blocked.status_code == 429
    assert blocked.json() == RATE_LIMITED_BODY
    # Chặn trước khi verify: mật khẩu cũ đúng vẫn bị 429 trong cửa sổ.
    correct_old = client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "matkhaumoi123"})
    assert correct_old.status_code == 429

    fake_clock.advance(minutes=15, seconds=1)
    changed = client.post(PASSWORD, json={"old_password": PASSWORD_VALUE, "new_password": "matkhaumoi123"})
    assert changed.status_code == 204
    client.cookies.clear()
    assert _login(client, password="matkhaumoi123").status_code == 200
