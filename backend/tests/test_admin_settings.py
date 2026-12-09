"""Hợp đồng cấu hình khoá OpenRouter `/api/admin/settings/openrouter-key` (P5-04).

`conftest.py` chưa truncate bảng `settings` nên file này tự dọn bảng đó.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import psycopg
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeLLMClient
from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.app_settings import resolve_effective_settings
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.providers.openrouter import OpenRouterDecisionClient, OpenRouterLLMClient
from traffic_law_chatbot.providers.ports import DecisionClient, LLMClient, Message
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

KEY_PATH = "/api/admin/settings/openrouter-key"
SESSION_PATH = "/api/admin/session"
REGISTER_PATH = "/api/auth/register"
CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
GATE_URL = "https://openrouter.ai/api/alpha/decisions"
ADMIN_EMAIL = "quantri@example.com"
PASSWORD_VALUE = "matkhau123"
SETTINGS_KEY = "test-settings-key-p5-04"
ROTATED_SETTINGS_KEY = "settings-key-da-xoay"
DB_KEY = "sk-or-v1-alphaAAAA1111wxyz"
DB_KEY_MASKED = "sk-or-…wxyz"
DB_KEY_2 = "sk-or-v1-betaBBBB2222mnop"
DB_KEY_2_MASKED = "sk-or-…mnop"
ENV_KEY = "sk-or-v1-envenvCCCC3333qwer"
ENV_KEY_MASKED = "sk-or-…qwer"
X_REQUESTED_WITH = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture(autouse=True)
def _clean_settings_table(test_database_url: str) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("TRUNCATE settings")
        conn.commit()


@contextmanager
def _make_client(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    *,
    llm_client: LLMClient | None = None,
    decision_client: DecisionClient | None = None,
    **settings_overrides: object,
) -> Iterator[tuple[TestClient, FastAPI]]:
    settings_kwargs: dict[str, object] = {
        "database_url": test_database_url,
        "settings_key": SETTINGS_KEY,
        "openrouter_api_key": "",
    }
    settings_kwargs.update(settings_overrides)
    app = create_app(
        settings=Settings(**settings_kwargs),  # type: ignore[arg-type]
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
        llm_client=llm_client,
        decision_client=decision_client,
    )
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client, app


def _login_admin(client: TestClient, test_database_url: str, role: str = "super_admin") -> None:
    response = client.post(REGISTER_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE accounts SET role = %s WHERE email = %s", (role, ADMIN_EMAIL))
        conn.commit()
    client.cookies.clear()
    response = client.post(SESSION_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text


def _login_existing(client: TestClient) -> None:
    response = client.post(SESSION_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text


def _settings_count(test_database_url: str) -> int:
    with psycopg.connect(test_database_url) as conn:
        return int(conn.execute("SELECT count(*) FROM settings WHERE key = 'openrouter_api_key'").fetchone()[0])


def _put_key(client: TestClient, key: str):
    return client.put(KEY_PATH, json={"key": key}, headers=X_REQUESTED_WITH)


def test_put_then_get_masks_key_and_bumps_version(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)

        initial = client.get(KEY_PATH)
        assert initial.status_code == 200, initial.text
        body = initial.json()
        assert body["configured"] is False
        assert body["masked"] is None
        assert body["source"] is None
        assert body["version"] == 0
        assert body["env_fallback"] is False
        assert body["settings_ready"] is True
        assert body["decrypt_failed"] is False
        assert body["jev"]["warning"] is not None

        saved = _put_key(client, DB_KEY)
        assert saved.status_code == 200, saved.text
        assert saved.json()["configured"] is True
        assert saved.json()["masked"] == DB_KEY_MASKED
        assert saved.json()["version"] == 1
        assert saved.json()["updated_at"]

        with psycopg.connect(test_database_url) as conn:
            ciphertext, nonce, version, updated_by = conn.execute(
                "SELECT ciphertext, nonce, version, updated_by FROM settings WHERE key = 'openrouter_api_key'"
            ).fetchone()
        assert version == 1
        assert len(nonce) == 12
        assert DB_KEY.encode() not in bytes(ciphertext)
        assert updated_by == ADMIN_EMAIL
        first_nonce = bytes(nonce)

        status = client.get(KEY_PATH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["configured"] is True
        assert body["masked"] == DB_KEY_MASKED
        assert body["source"] == "db"
        assert body["version"] == 1
        assert body["updated_by"] == ADMIN_EMAIL
        assert body["decrypt_failed"] is False
        assert body["jev"]["warning"] is None
        assert DB_KEY not in status.text
        assert DB_KEY not in saved.text

        second = _put_key(client, DB_KEY_2)
        assert second.status_code == 200, second.text
        assert second.json()["version"] == 2
        assert second.json()["masked"] == DB_KEY_2_MASKED
        assert client.get(KEY_PATH).json()["masked"] == DB_KEY_2_MASKED

        # Mỗi PUT niêm phong lại với nonce ngẫu nhiên mới (kể cả khi version tăng nguyên tử).
        with psycopg.connect(test_database_url) as conn:
            second_nonce = bytes(
                conn.execute("SELECT nonce FROM settings WHERE key = 'openrouter_api_key'").fetchone()[0]
            )
        assert second_nonce != first_nonce


def test_missing_settings_key_get_reports_reason_and_put_409_without_storing(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock, settings_key="") as (client, _app):
        _login_admin(client, test_database_url)

        status = client.get(KEY_PATH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["settings_ready"] is False
        assert body["reason"]
        assert body["configured"] is False

        saved = _put_key(client, DB_KEY)
        assert saved.status_code == 409, saved.text
        assert isinstance(saved.json()["detail"], str)
        assert _settings_count(test_database_url) == 0


@pytest.mark.parametrize(
    ("env_key", "expected_source", "expected_masked"),
    [(ENV_KEY, "env", ENV_KEY_MASKED), ("", None, None)],
)
def test_rotated_settings_key_decrypt_failed_falls_back_to_env(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    env_key: str,
    expected_source: str | None,
    expected_masked: str | None,
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)
        assert _put_key(client, DB_KEY).status_code == 200

    with _make_client(
        test_database_url,
        password_hasher,
        rate_limiter,
        fake_clock,
        settings_key=ROTATED_SETTINGS_KEY,
        openrouter_api_key=env_key,
    ) as (rotated_client, _app):
        _login_existing(rotated_client)
        status = rotated_client.get(KEY_PATH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["decrypt_failed"] is True
        assert body["settings_ready"] is True
        assert body["source"] == expected_source
        assert body["masked"] == expected_masked
        assert body["configured"] is (expected_source is not None)
        assert body["env_fallback"] is bool(env_key)
        assert DB_KEY not in status.text


def test_corrupted_stored_version_reports_decrypt_failed(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    # Vòng 2: `version` là một phần của AAD khi niêm phong; sửa cột này trong DB phải
    # khiến GET báo decrypt_failed (không có env fallback ở đây) thay vì trả khoá sai.
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)
        assert _put_key(client, DB_KEY).status_code == 200

        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE settings SET version = version + 10 WHERE key = 'openrouter_api_key'")
            conn.commit()

        status = client.get(KEY_PATH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["decrypt_failed"] is True
        assert body["configured"] is False
        assert body["source"] is None
        assert body["masked"] is None
        assert DB_KEY not in status.text


def test_env_only_key_reports_env_source(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock, openrouter_api_key=ENV_KEY) as (
        client,
        _app,
    ):
        _login_admin(client, test_database_url)
        status = client.get(KEY_PATH)
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["configured"] is True
        assert body["source"] == "env"
        assert body["masked"] == ENV_KEY_MASKED
        assert body["version"] == 0
        assert body["env_fallback"] is True
        assert body["jev"]["warning"] is None
        assert ENV_KEY not in status.text


def test_put_requires_csrf_header_and_admin_role(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)

        missing_header = client.put(KEY_PATH, json={"key": DB_KEY})
        assert missing_header.status_code == 403
        assert missing_header.json()["detail"] == "Thiếu header X-Requested-With: XMLHttpRequest"

        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE accounts SET role = 'user'")
            conn.commit()
        demoted = _put_key(client, DB_KEY)
        assert demoted.status_code == 403
        assert demoted.json()["detail"] == "Chỉ admin được truy cập"
        assert _settings_count(test_database_url) == 0

        client.cookies.clear()
        assert _put_key(client, DB_KEY).status_code == 401
        assert client.get(KEY_PATH).status_code == 401


def test_put_key_requires_super_admin_role(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url, role="admin")

        # Đọc trạng thái khoá vẫn mở cho admin thường; chỉ xoay khoá mới bị chặn.
        assert client.get(KEY_PATH).status_code == 200
        rejected = _put_key(client, DB_KEY)
        assert rejected.status_code == 403, rejected.text
        assert rejected.json()["detail"] == "Chỉ super_admin mới có quyền thay đổi khoá OpenRouter"
        assert _settings_count(test_database_url) == 0

        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE accounts SET role = 'super_admin'")
            conn.commit()
        allowed = _put_key(client, DB_KEY)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["version"] == 1
        assert _settings_count(test_database_url) == 1


@pytest.mark.parametrize(
    "bad_key",
    ["abc", "sk-or-short", "not-a-real-key-1234567890", "sk-or-v1-co khoang trang 1234"],
)
def test_invalid_key_returns_422_and_stores_nothing(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    bad_key: str,
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)
        response = _put_key(client, bad_key)
        assert response.status_code == 422, response.text
        assert isinstance(response.json()["detail"], str)
        assert _settings_count(test_database_url) == 0


def test_plaintext_key_never_logged(
    test_database_url: str,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)
        with caplog.at_level(logging.DEBUG):
            assert _put_key(client, DB_KEY).status_code == 200
            assert client.get(KEY_PATH).status_code == 200
    assert DB_KEY not in caplog.text


def test_put_rebuilds_app_owned_clients_only(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, app):
        _login_admin(client, test_database_url)
        old_llm = app.state.llm_client
        old_decision = app.state.decision_client
        assert isinstance(old_llm, OpenRouterLLMClient)
        assert isinstance(old_decision, OpenRouterDecisionClient)

        assert _put_key(client, DB_KEY).status_code == 200

        assert app.state.llm_client is not old_llm
        assert app.state.decision_client is not old_decision

        # Kiểm hành vi qua HTTP giả lập (không chạm thuộc tính private của client):
        # hai client vừa dựng lại phải gửi khoá mới trong header Authorization.
        gate_payload = json.loads(
            (Path(__file__).parent / "fixtures" / "openrouter" / "jev-gate-choice-phap_luat.json").read_text(
                encoding="utf-8"
            )
        )
        with respx.mock(assert_all_called=True) as router:
            chat_route = router.post(CHAT_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.0},
                    },
                )
            )
            gate_route = router.post(GATE_URL).mock(return_value=httpx.Response(200, json=gate_payload))
            asyncio.run(app.state.llm_client.complete([Message(role="user", content="mức phạt?")]))
            asyncio.run(app.state.decision_client.classify_gate("mức phạt không đội mũ bảo hiểm?"))
        assert chat_route.calls[0].request.headers["authorization"] == f"Bearer {DB_KEY}"
        assert gate_route.calls[0].request.headers["authorization"] == f"Bearer {DB_KEY}"

    fake_llm = FakeLLMClient()
    fake_decision = FakeDecisionClient()
    with _make_client(
        test_database_url,
        password_hasher,
        rate_limiter,
        fake_clock,
        llm_client=fake_llm,
        decision_client=fake_decision,
    ) as (client, app):
        _login_existing(client)
        assert _put_key(client, DB_KEY_2).status_code == 200
        assert app.state.llm_client is fake_llm
        assert app.state.decision_client is fake_decision


def test_startup_resolution_prefers_db_key_over_env(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(test_database_url, password_hasher, rate_limiter, fake_clock) as (client, _app):
        _login_admin(client, test_database_url)
        assert _put_key(client, DB_KEY).status_code == 200

    env_settings = Settings(
        database_url=test_database_url,
        settings_key=SETTINGS_KEY,
        openrouter_api_key=ENV_KEY,
    )

    async def _call() -> None:
        pool = create_pool(test_database_url)
        await pool.open()
        try:
            # Cùng bước lifespan gọi trước khi dựng client (ticket 06).
            effective = await resolve_effective_settings(pool, env_settings)
        finally:
            await pool.close()
        http_client = httpx.AsyncClient()
        try:
            await OpenRouterLLMClient(http_client, effective).complete([Message(role="user", content="mức phạt?")])
        finally:
            await http_client.aclose()

    with respx.mock(assert_all_called=True) as router:
        route = router.post(CHAT_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.0},
                },
            )
        )
        asyncio.run(_call())
    assert route.calls[0].request.headers["authorization"] == f"Bearer {DB_KEY}"


def test_jev_warning_when_enabled_without_model(
    test_database_url: str, password_hasher: PasswordHasher, rate_limiter: RateLimiter, fake_clock: FakeClock
) -> None:
    with _make_client(
        test_database_url,
        password_hasher,
        rate_limiter,
        fake_clock,
        openrouter_api_key=ENV_KEY,
        jev_enabled=True,
        jev_model="",
    ) as (client, _app):
        _login_admin(client, test_database_url)
        body = client.get(KEY_PATH).json()
        assert body["jev"]["enabled"] is True
        assert body["jev"]["model"] == ""
        assert body["jev"]["warning"]
        assert "JEV_MODEL" in body["jev"]["warning"]
