"""Hợp đồng quản lý tài khoản `/api/admin/accounts/*` và bootstrap super_admin (P5-02)."""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

ACCOUNTS = "/api/admin/accounts"
SESSION = "/api/admin/session"
REGISTER = "/api/auth/register"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
SUPER_EMAIL = "super@example.com"
SUPER2_EMAIL = "super-2@example.com"
TARGET_SUPER_EMAIL = "super-dich@example.com"
ADMIN_EMAIL = "admin@example.com"
ADMIN2_EMAIL = "admin2@example.com"
TARGET_EMAIL = "nguoidung@example.com"
OTHER_EMAIL = "nguoikhac@example.com"
BOOT_EMAIL = "chup-dau@example.com"
EXISTING_SUPER_EMAIL = "super-cu@example.com"
PASSWORD_VALUE = "matkhau123"
NEW_PASSWORD = "mat-khau-tam-456"
BOOT_PASSWORD = "matkhau-bootstrap-1"
ORIGINAL_BOOT_PASSWORD = "matkhau-goc-789"
WRITE_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
SEEDED_QUESTION = "Mức phạt nồng độ cồn khi lái xe máy là bao nhiêu?"
SEEDED_ANSWER = "câu trả lời mẫu"


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Dùng `app` của conftest (bootstrap đã tắt ở đó); router admin đã wire trong `create_app`.
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client


def _bootstrap_client(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    email: str,
    password: str,
) -> TestClient:
    """Client chưa vào lifespan; dùng bằng `with` để chạy bootstrap lúc khởi động."""
    boot_app = create_app(
        settings=Settings(
            database_url=test_database_url,
            bootstrap_super_admin_email=email,
            bootstrap_super_admin_password=password,
        ),
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
    )
    return TestClient(boot_app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"})


def _register(client: TestClient, email: str, password: str = PASSWORD_VALUE):
    response = client.post(REGISTER, json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response


def _execute(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(query, params)


def _scalar(test_database_url: str, query: str, params: tuple[object, ...] = ()):
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _account_row(test_database_url: str, email: str) -> dict | None:
    with psycopg.connect(test_database_url) as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT id, email, password_hash, role, locked FROM accounts WHERE lower(email) = %s",
            (email,),
        ).fetchone()


def _account_id(test_database_url: str, email: str) -> int:
    row = _account_row(test_database_url, email)
    assert row is not None
    return int(row["id"])


def _make_account(
    client: TestClient,
    test_database_url: str,
    email: str,
    role: str,
    password: str = PASSWORD_VALUE,
) -> int:
    _register(client, email, password)
    _execute(test_database_url, "UPDATE accounts SET role = %s WHERE email = %s", (role, email))
    client.cookies.clear()
    return _account_id(test_database_url, email)


def _admin_login(client: TestClient, email: str, password: str = PASSWORD_VALUE):
    response = client.post(SESSION, json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response


def _login_as_super(client: TestClient, test_database_url: str) -> int:
    super_id = _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    _admin_login(client, SUPER_EMAIL)
    return super_id


def _seed_question_data(test_database_url: str, account_id: int, question: str = SEEDED_QUESTION) -> tuple[int, int]:
    with psycopg.connect(test_database_url) as conn, conn.cursor() as cur:
        conversation_id = cur.execute(
            "INSERT INTO conversations (account_id, title) VALUES (%s, %s) RETURNING id",
            (account_id, question),
        ).fetchone()[0]
        trace_id = cur.execute(
            """
            INSERT INTO traces (account_id, conversation_id, question, status, detail)
            VALUES (%s, %s, %s, 'answer', %s) RETURNING id
            """,
            (account_id, conversation_id, question, Jsonb({"answer_text": SEEDED_ANSWER})),
        ).fetchone()[0]
        cur.execute(
            """
            INSERT INTO turns (conversation_id, trace_id, question, payload, answer_text)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (conversation_id, trace_id, question, Jsonb({"events": []}), SEEDED_ANSWER),
        )
    return int(conversation_id), int(trace_id)


def test_list_accounts_returns_all_with_derived_is_admin(client: TestClient, test_database_url: str) -> None:
    super_id = _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    admin_id = _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    user_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")

    assert client.get(ACCOUNTS).status_code == 401

    _admin_login(client, SUPER_EMAIL)
    response = client.get(ACCOUNTS)
    assert response.status_code == 200, response.text
    accounts = response.json()
    assert [account["id"] for account in accounts] == [super_id, admin_id, user_id]
    assert [account["email"] for account in accounts] == [SUPER_EMAIL, ADMIN_EMAIL, TARGET_EMAIL]
    assert [(account["role"], account["is_admin"]) for account in accounts] == [
        ("super_admin", True),
        ("admin", True),
        ("user", False),
    ]
    for account in accounts:
        assert set(account) == {"id", "email", "is_admin", "role", "locked", "created_at"}
        assert account["locked"] is False
        assert isinstance(account["created_at"], str)


def test_lock_blocks_login_and_existing_session_then_unlock_restores(
    client: TestClient, test_database_url: str
) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    # Đăng nhập bằng tài khoản đích để lấy phiên user thật của chính nó.
    target_user_token = client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE}).cookies.get(
        "tlc_session"
    )

    client.cookies.clear()
    _admin_login(client, SUPER_EMAIL)
    locked = client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": True}, headers=WRITE_HEADERS)
    assert locked.status_code == 200, locked.text
    assert locked.json() == {"ok": True}
    assert _scalar(test_database_url, "SELECT locked FROM accounts WHERE id = %s", (target_id,)) is True

    client.cookies.clear()
    blocked_login = client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE})
    assert blocked_login.status_code == 403
    assert blocked_login.json()["detail"] == "Tài khoản đã bị khoá"

    assert target_user_token
    client.cookies.clear()
    client.cookies.set("tlc_session", target_user_token)
    stale_session = client.get(ME)
    assert stale_session.status_code == 403
    assert stale_session.json()["detail"] == "Tài khoản đã bị khoá"

    client.cookies.clear()
    _admin_login(client, SUPER_EMAIL)
    assert client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": False}, headers=WRITE_HEADERS).status_code == 200
    client.cookies.clear()
    assert client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE}).status_code == 200


def test_write_endpoints_require_csrf_header_and_valid_origin(client: TestClient, test_database_url: str) -> None:
    super_id = _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    _admin_login(client, SUPER_EMAIL)

    missing_header = client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": True})
    assert missing_header.status_code == 403
    assert missing_header.json()["detail"] == "Thiếu header X-Requested-With: XMLHttpRequest"
    assert _scalar(test_database_url, "SELECT locked FROM accounts WHERE id = %s", (target_id,)) is False

    bad_origin = client.post(
        f"{ACCOUNTS}/{target_id}/lock",
        json={"locked": True},
        headers={**WRITE_HEADERS, "Origin": "http://evil.example"},
    )
    assert bad_origin.status_code == 403
    assert bad_origin.json()["detail"] == "origin_khong_hop_le"
    assert _scalar(test_database_url, "SELECT locked FROM accounts WHERE id = %s", (target_id,)) is False

    missing_delete_header = client.delete(f"{ACCOUNTS}/{target_id}")
    assert missing_delete_header.status_code == 403
    assert _account_row(test_database_url, TARGET_EMAIL) is not None
    assert _account_id(test_database_url, SUPER_EMAIL) == super_id


def test_temp_password_revokes_every_session_of_target(client: TestClient, test_database_url: str) -> None:
    _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "admin")
    user_token = client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE}).cookies.get("tlc_session")
    admin_token = _admin_login(client, TARGET_EMAIL).cookies.get("tlc_admin")
    assert user_token and admin_token

    client.cookies.clear()
    _admin_login(client, SUPER_EMAIL)
    changed = client.post(f"{ACCOUNTS}/{target_id}/password", json={"password": NEW_PASSWORD}, headers=WRITE_HEADERS)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"ok": True}

    client.cookies.clear()
    assert client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE}).status_code == 401
    assert client.post(LOGIN, json={"email": TARGET_EMAIL, "password": NEW_PASSWORD}).status_code == 200

    client.cookies.clear()
    client.cookies.set("tlc_session", user_token)
    assert client.get(ME).status_code == 401

    client.cookies.clear()
    client.cookies.set("tlc_admin", admin_token)
    assert client.get(SESSION).status_code == 401


def test_temp_password_for_self_keeps_current_admin_session(client: TestClient, test_database_url: str) -> None:
    super_id = _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    user_token = client.post(LOGIN, json={"email": SUPER_EMAIL, "password": PASSWORD_VALUE}).cookies.get("tlc_session")
    assert user_token
    _admin_login(client, SUPER_EMAIL)

    changed = client.post(f"{ACCOUNTS}/{super_id}/password", json={"password": NEW_PASSWORD}, headers=WRITE_HEADERS)
    assert changed.status_code == 200, changed.text
    # Phiên admin đang gọi vẫn sống; phiên user cũ của chính tài khoản bị thu hồi.
    assert client.get(SESSION).status_code == 200

    client.cookies.clear()
    client.cookies.set("tlc_session", user_token)
    assert client.get(ME).status_code == 401

    client.cookies.clear()
    assert client.post(SESSION, json={"email": SUPER_EMAIL, "password": PASSWORD_VALUE}).status_code == 401
    assert _admin_login(client, SUPER_EMAIL, NEW_PASSWORD).status_code == 200


def test_temp_password_validates_length(client: TestClient, test_database_url: str) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    _admin_login(client, SUPER_EMAIL)

    too_short = client.post(f"{ACCOUNTS}/{target_id}/password", json={"password": "ngan"}, headers=WRITE_HEADERS)
    assert too_short.status_code == 422
    client.cookies.clear()
    assert client.post(LOGIN, json={"email": TARGET_EMAIL, "password": PASSWORD_VALUE}).status_code == 200


def test_role_endpoint_accepts_is_admin_and_role_with_role_winning(client: TestClient, test_database_url: str) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    _admin_login(client, SUPER_EMAIL)

    def set_role(payload: dict) -> None:
        response = client.post(f"{ACCOUNTS}/{target_id}/admin", json=payload, headers=WRITE_HEADERS)
        assert response.status_code == 200, response.text

    def db_role() -> str:
        return str(_scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (target_id,)))

    set_role({"is_admin": True})
    assert db_role() == "admin"
    set_role({"is_admin": False})
    assert db_role() == "user"
    set_role({"is_admin": False, "role": "admin"})
    assert db_role() == "admin"
    set_role({"role": "user"})
    assert db_role() == "user"

    assert client.post(f"{ACCOUNTS}/{target_id}/admin", json={}, headers=WRITE_HEADERS).status_code == 422
    assert client.post(f"{ACCOUNTS}/{target_id}/admin", json={"role": "king"}, headers=WRITE_HEADERS).status_code == 422


def test_regular_admin_cannot_grant_super_admin_but_can_promote_to_admin(
    client: TestClient, test_database_url: str
) -> None:
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    _admin_login(client, ADMIN_EMAIL)

    granted = client.post(f"{ACCOUNTS}/{target_id}/admin", json={"role": "super_admin"}, headers=WRITE_HEADERS)
    assert granted.status_code == 403
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (target_id,)) == "user"

    promoted = client.post(f"{ACCOUNTS}/{target_id}/admin", json={"is_admin": True}, headers=WRITE_HEADERS)
    assert promoted.status_code == 200, promoted.text
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (target_id,)) == "admin"


def test_super_admin_grants_super_admin_and_regular_admin_cannot_revoke_it(
    client: TestClient, test_database_url: str
) -> None:
    _login_as_super(client, test_database_url)
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    _admin_login(client, SUPER_EMAIL)

    granted = client.post(f"{ACCOUNTS}/{target_id}/admin", json={"role": "super_admin"}, headers=WRITE_HEADERS)
    assert granted.status_code == 200, granted.text
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (target_id,)) == "super_admin"

    client.cookies.clear()
    _admin_login(client, ADMIN_EMAIL)
    revoked = client.post(f"{ACCOUNTS}/{target_id}/admin", json={"role": "admin"}, headers=WRITE_HEADERS)
    assert revoked.status_code == 403
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (target_id,)) == "super_admin"


def test_cannot_demote_self(client: TestClient, test_database_url: str) -> None:
    super_id = _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")

    _admin_login(client, SUPER_EMAIL)
    self_demote = client.post(f"{ACCOUNTS}/{super_id}/admin", json={"role": "admin"}, headers=WRITE_HEADERS)
    assert self_demote.status_code == 409
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (super_id,)) == "super_admin"

    client.cookies.clear()
    _admin_login(client, ADMIN_EMAIL)
    admin_id = _account_id(test_database_url, ADMIN_EMAIL)
    self_demote_admin = client.post(f"{ACCOUNTS}/{admin_id}/admin", json={"is_admin": False}, headers=WRITE_HEADERS)
    assert self_demote_admin.status_code == 409
    assert _scalar(test_database_url, "SELECT role FROM accounts WHERE id = %s", (admin_id,)) == "admin"


def test_regular_admin_cannot_operate_on_super_admin(client: TestClient, test_database_url: str) -> None:
    # Vòng 2 (blocker): admin thường không đặt mật khẩu/khoá/xoá được super_admin.
    _make_account(client, test_database_url, SUPER_EMAIL, "super_admin")
    target_id = _make_account(client, test_database_url, TARGET_SUPER_EMAIL, "super_admin")
    _make_account(client, test_database_url, ADMIN_EMAIL, "admin")
    before = _account_row(test_database_url, TARGET_SUPER_EMAIL)
    assert before is not None

    _admin_login(client, ADMIN_EMAIL)
    assert (
        client.post(
            f"{ACCOUNTS}/{target_id}/password", json={"password": NEW_PASSWORD}, headers=WRITE_HEADERS
        ).status_code
        == 403
    )
    assert client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": True}, headers=WRITE_HEADERS).status_code == 403
    assert client.delete(f"{ACCOUNTS}/{target_id}", headers=WRITE_HEADERS).status_code == 403

    after = _account_row(test_database_url, TARGET_SUPER_EMAIL)
    assert after is not None
    assert after["password_hash"] == before["password_hash"]
    assert after["locked"] is False

    # super_admin tự thao tác trên super_admin khác thì được.
    client.cookies.clear()
    _admin_login(client, SUPER_EMAIL)
    assert (
        client.post(
            f"{ACCOUNTS}/{target_id}/password", json={"password": NEW_PASSWORD}, headers=WRITE_HEADERS
        ).status_code
        == 200
    )
    assert client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": True}, headers=WRITE_HEADERS).status_code == 200
    assert client.post(f"{ACCOUNTS}/{target_id}/lock", json={"locked": False}, headers=WRITE_HEADERS).status_code == 200
    assert client.delete(f"{ACCOUNTS}/{target_id}", headers=WRITE_HEADERS).status_code == 204
    assert _account_row(test_database_url, TARGET_SUPER_EMAIL) is None


def test_last_active_super_admin_cannot_be_demoted_or_deleted(client: TestClient, test_database_url: str) -> None:
    # Vòng 2: super_admin đã khoá không tính là "còn hoạt động"; còn đúng một super chưa khoá
    # thì super đó không bị hạ quyền/xoá (kể cả khi đích là super đã khoá) và không tự khoá mình.
    super_id = _login_as_super(client, test_database_url)
    second_id = _make_account(client, test_database_url, SUPER2_EMAIL, "super_admin")
    _admin_login(client, SUPER_EMAIL)

    assert client.post(f"{ACCOUNTS}/{second_id}/lock", json={"locked": True}, headers=WRITE_HEADERS).status_code == 200

    demoted = client.post(f"{ACCOUNTS}/{second_id}/admin", json={"role": "admin"}, headers=WRITE_HEADERS)
    assert demoted.status_code == 409
    deleted = client.delete(f"{ACCOUNTS}/{second_id}", headers=WRITE_HEADERS)
    assert deleted.status_code == 409

    second = _account_row(test_database_url, SUPER2_EMAIL)
    assert second is not None
    assert second["role"] == "super_admin"
    assert second["locked"] is True

    self_locked = client.post(f"{ACCOUNTS}/{super_id}/lock", json={"locked": True}, headers=WRITE_HEADERS)
    assert self_locked.status_code == 409
    assert _scalar(test_database_url, "SELECT locked FROM accounts WHERE id = %s", (super_id,)) is False


def test_bootstrap_rescues_when_only_super_admin_is_locked(
    client: TestClient,
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    # Vòng 2: mọi super_admin đều khoá (trạng thái cũ/lỗi người vận hành) -> bootstrap mở khoá
    # tài khoản theo BOOTSTRAP_*, giữ nguyên mật khẩu cũ thay vì nằm im như trước.
    _make_account(client, test_database_url, EXISTING_SUPER_EMAIL, "super_admin")
    before = _account_row(test_database_url, EXISTING_SUPER_EMAIL)
    assert before is not None
    _execute(test_database_url, "UPDATE accounts SET locked = true WHERE email = %s", (EXISTING_SUPER_EMAIL,))

    with _bootstrap_client(
        test_database_url, password_hasher, rate_limiter, fake_clock, EXISTING_SUPER_EMAIL, BOOT_PASSWORD
    ) as boot_client:
        rescued = _account_row(test_database_url, EXISTING_SUPER_EMAIL)
        assert rescued is not None
        assert rescued["role"] == "super_admin"
        assert rescued["locked"] is False
        assert rescued["password_hash"] == before["password_hash"]
        assert (
            boot_client.post(SESSION, json={"email": EXISTING_SUPER_EMAIL, "password": PASSWORD_VALUE}).status_code
            == 200
        )
        assert (
            boot_client.post(SESSION, json={"email": EXISTING_SUPER_EMAIL, "password": BOOT_PASSWORD}).status_code
            == 401
        )


def test_cannot_delete_self_and_missing_accounts_return_404(client: TestClient, test_database_url: str) -> None:
    super_id = _login_as_super(client, test_database_url)

    assert client.delete(f"{ACCOUNTS}/{super_id}", headers=WRITE_HEADERS).status_code == 409
    assert _account_row(test_database_url, SUPER_EMAIL) is not None

    assert client.delete(f"{ACCOUNTS}/999999", headers=WRITE_HEADERS).status_code == 404
    assert client.post(f"{ACCOUNTS}/999999/lock", json={"locked": True}, headers=WRITE_HEADERS).status_code == 404
    assert client.post(f"{ACCOUNTS}/999999/admin", json={"role": "admin"}, headers=WRITE_HEADERS).status_code == 404
    assert (
        client.post(f"{ACCOUNTS}/999999/password", json={"password": NEW_PASSWORD}, headers=WRITE_HEADERS).status_code
        == 404
    )


def test_delete_preserves_copilot_audit(client: TestClient, test_database_url: str) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "admin")
    with psycopg.connect(test_database_url) as conn:
        conn.execute(
            "INSERT INTO copilot_feedback_resolutions (feedback_kind, feedback_id, resolved_by_account_id) "
            "VALUES ('rating', 1, %s)", (target_id,),
        )
    _admin_login(client, SUPER_EMAIL)
    response = client.delete(f"{ACCOUNTS}/{target_id}", headers=WRITE_HEADERS)
    assert response.status_code == 409 and "Copilot" in response.json()["detail"]
    assert _account_row(test_database_url, TARGET_EMAIL) is not None


def test_delete_without_purge_keeps_trace_question(client: TestClient, test_database_url: str) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    conversation_id, trace_id = _seed_question_data(test_database_url, target_id)
    _admin_login(client, SUPER_EMAIL)

    deleted = client.delete(f"{ACCOUNTS}/{target_id}", headers=WRITE_HEADERS)
    assert deleted.status_code == 204, deleted.text
    assert _account_row(test_database_url, TARGET_EMAIL) is None
    assert _scalar(test_database_url, "SELECT account_id FROM traces WHERE id = %s", (trace_id,)) is None
    assert _scalar(test_database_url, "SELECT question FROM traces WHERE id = %s", (trace_id,)) == SEEDED_QUESTION
    assert _scalar(test_database_url, "SELECT count(*) FROM conversations WHERE id = %s", (conversation_id,)) == 0


def test_delete_with_purge_questions_removes_question_text(client: TestClient, test_database_url: str) -> None:
    _login_as_super(client, test_database_url)
    target_id = _make_account(client, test_database_url, TARGET_EMAIL, "user")
    other_id = _make_account(client, test_database_url, OTHER_EMAIL, "user")
    _, trace_id = _seed_question_data(test_database_url, target_id)
    _, other_trace_id = _seed_question_data(test_database_url, other_id, "Câu hỏi của người khác")
    _admin_login(client, SUPER_EMAIL)

    deleted = client.delete(f"{ACCOUNTS}/{target_id}?purge_questions=true", headers=WRITE_HEADERS)
    assert deleted.status_code == 204, deleted.text
    assert _account_row(test_database_url, TARGET_EMAIL) is None
    assert _scalar(test_database_url, "SELECT question FROM traces WHERE id = %s", (trace_id,)) is None
    # Chỉ xoá câu hỏi: đáp án trong `detail` của trace vẫn còn.
    assert (
        _scalar(test_database_url, "SELECT detail->>'answer_text' FROM traces WHERE id = %s", (trace_id,))
        == SEEDED_ANSWER
    )
    assert _scalar(test_database_url, "SELECT count(*) FROM turns WHERE question = %s", (SEEDED_QUESTION,)) == 0
    # Purge chỉ áp dụng cho tài khoản bị xoá.
    assert (
        _scalar(test_database_url, "SELECT question FROM traces WHERE id = %s", (other_trace_id,))
        == "Câu hỏi của người khác"
    )


def test_bootstrap_creates_super_admin_and_is_idempotent(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    with _bootstrap_client(test_database_url, password_hasher, rate_limiter, fake_clock, BOOT_EMAIL, BOOT_PASSWORD):
        created = _account_row(test_database_url, BOOT_EMAIL)
        assert created is not None
        assert created["role"] == "super_admin"
        assert created["password_hash"] != BOOT_PASSWORD
        first_hash = created["password_hash"]

    with _bootstrap_client(
        test_database_url, password_hasher, rate_limiter, fake_clock, BOOT_EMAIL, BOOT_PASSWORD
    ) as boot_client:
        assert _scalar(test_database_url, "SELECT count(*) FROM accounts WHERE lower(email) = %s", (BOOT_EMAIL,)) == 1
        rerun = _account_row(test_database_url, BOOT_EMAIL)
        assert rerun is not None
        assert rerun["password_hash"] == first_hash
        logged_in = boot_client.post(SESSION, json={"email": BOOT_EMAIL, "password": BOOT_PASSWORD})
        assert logged_in.status_code == 200, logged_in.text
        assert logged_in.json()["role"] == "super_admin"


def test_bootstrap_promotes_existing_account_without_overwriting_password(
    client: TestClient,
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    _register(client, BOOT_EMAIL, ORIGINAL_BOOT_PASSWORD)
    before = _account_row(test_database_url, BOOT_EMAIL)
    assert before is not None
    assert before["role"] == "user"

    with _bootstrap_client(
        test_database_url, password_hasher, rate_limiter, fake_clock, BOOT_EMAIL, BOOT_PASSWORD
    ) as boot_client:
        promoted = _account_row(test_database_url, BOOT_EMAIL)
        assert promoted is not None
        assert promoted["role"] == "super_admin"
        assert promoted["password_hash"] == before["password_hash"]
        # Mật khẩu bootstrap không ghi đè mật khẩu gốc của tài khoản đã tồn tại.
        assert boot_client.post(SESSION, json={"email": BOOT_EMAIL, "password": BOOT_PASSWORD}).status_code == 401
        assert (
            boot_client.post(SESSION, json={"email": BOOT_EMAIL, "password": ORIGINAL_BOOT_PASSWORD}).status_code == 200
        )


def test_bootstrap_does_nothing_when_super_admin_already_exists(
    client: TestClient,
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    _make_account(client, test_database_url, EXISTING_SUPER_EMAIL, "super_admin")
    before = _account_row(test_database_url, EXISTING_SUPER_EMAIL)
    assert before is not None

    with _bootstrap_client(test_database_url, password_hasher, rate_limiter, fake_clock, BOOT_EMAIL, BOOT_PASSWORD):
        assert _account_row(test_database_url, BOOT_EMAIL) is None
        existing = _account_row(test_database_url, EXISTING_SUPER_EMAIL)
        assert existing is not None
        assert existing["role"] == "super_admin"
        assert existing["password_hash"] == before["password_hash"]
        assert _scalar(test_database_url, "SELECT count(*) FROM accounts") == 1
