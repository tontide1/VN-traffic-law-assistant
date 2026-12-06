"""Bảo mật nền P4: Argon2id, token/cookie phiên, rate limit, origin và client IP."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from argon2 import PasswordHasher as Argon2PasswordHasher
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from tests.support import FakeClock
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.security.client_ip import client_ip_hash, resolve_client_ip
from traffic_law_chatbot.security.origin import enforce_origin
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter
from traffic_law_chatbot.security.sessions import (
    SESSION_MAX_AGE_SECONDS,
    clear_session_cookie,
    cleared_session_cookie_header,
    generate_session_token,
    hash_session_token,
    session_expiry,
    set_session_cookie,
)


def _request(
    method: str = "POST",
    headers: dict[str, str] | None = None,
    client: tuple[str, int] | None = ("127.0.0.1", 50000),
) -> Request:
    raw_headers = [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/api/auth/login",
            "headers": raw_headers,
            "client": client,
        }
    )


def test_default_argon2id_parameters_are_locked() -> None:
    hasher = PasswordHasher()
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism) == (3, 65536, 4)


def test_hash_and_verify_password(password_hasher: PasswordHasher) -> None:
    password_hash = password_hasher.hash("matkhau123")
    assert password_hash.startswith("$argon2id$")
    assert password_hasher.verify(password_hash, "matkhau123") is True
    assert password_hasher.verify(password_hash, "sai-mat-khau") is False
    assert password_hasher.verify("khong-phai-hash", "matkhau123") is False


def test_dummy_verify_always_rejects(password_hasher: PasswordHasher) -> None:
    assert password_hasher.verify_dummy("bat-ky-mat-khau") is False


def test_needs_rehash_detects_lighter_parameters(password_hasher: PasswordHasher) -> None:
    password_hash = password_hasher.hash("matkhau123")
    default_hasher = PasswordHasher(Argon2PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4))
    assert default_hasher.needs_rehash(password_hash) is True


def test_session_token_is_random_and_hash_is_sha256_hex() -> None:
    first = generate_session_token()
    second = generate_session_token()
    assert first != second
    assert hash_session_token(first) == hashlib.sha256(first.encode()).hexdigest()
    assert len(hash_session_token(first)) == 64


def test_session_cookie_flags_and_ttl() -> None:
    settings = Settings(cookie_secure=False)
    response = Response()
    set_session_cookie(response, "token-abc", settings)
    header = response.headers["set-cookie"]
    assert header.startswith("tlc_session=token-abc")
    assert "Path=/" in header
    assert "HttpOnly" in header
    assert "SameSite=lax" in header
    assert f"Max-Age={SESSION_MAX_AGE_SECONDS}" in header
    assert "Secure" not in header

    clock = FakeClock()
    assert session_expiry(clock) - clock.now() == timedelta(days=30)


def test_secure_cookie_and_clearing_header() -> None:
    settings = Settings(cookie_secure=True)
    response = Response()
    set_session_cookie(response, "token-abc", settings)
    assert "Secure" in response.headers["set-cookie"]

    cleared = Response()
    clear_session_cookie(cleared, settings)
    header = cleared.headers["set-cookie"]
    assert "Max-Age=0" in header
    assert "Secure" in header
    assert "tlc_session=" in cleared_session_cookie_header(settings)


def test_rate_limit_blocks_at_threshold_and_recovers_after_window() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock)
    key = "login-pair:127.0.0.1:a@example.com"
    window = timedelta(minutes=15)

    for _ in range(5):
        assert limiter.allowed(key, 5, window)
        limiter.record(key, window)
    assert limiter.allowed(key, 5, window) is False

    clock.advance(minutes=15, seconds=1)
    assert limiter.allowed(key, 5, window) is True
    limiter.record(key, window)
    assert limiter.allowed(key, 5, window) is True


def test_rate_limit_reset_clears_key() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock)
    window = timedelta(hours=1)
    for _ in range(3):
        limiter.record("register-ip:127.0.0.1", window)
    assert limiter.allowed("register-ip:127.0.0.1", 3, window) is False
    limiter.reset("register-ip:127.0.0.1")
    assert limiter.allowed("register-ip:127.0.0.1", 3, window) is True


def test_origin_same_origin_passes_and_cross_origin_rejected() -> None:
    settings = Settings()
    enforce_origin(_request(headers={"origin": "http://localhost:5173"}), settings)
    with pytest.raises(HTTPException) as exc_info:
        enforce_origin(_request(headers={"origin": "http://evil.example"}), settings)
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "origin_khong_hop_le"


def test_origin_referer_fallback_and_safe_methods_skip() -> None:
    settings = Settings()
    enforce_origin(_request(headers={"referer": "http://localhost:5173/chat?q=1"}), settings)
    # GET không kiểm origin dù header lệch.
    enforce_origin(_request(method="GET", headers={"origin": "http://evil.example"}), settings)


def test_missing_origin_depends_on_cookie_secure() -> None:
    enforce_origin(_request(), Settings(cookie_secure=False))
    with pytest.raises(HTTPException) as exc_info:
        enforce_origin(_request(), Settings(cookie_secure=True))
    assert exc_info.value.detail == "origin_khong_hop_le"


def test_client_ip_trusts_proxy_only_from_trusted_socket() -> None:
    settings = Settings(trusted_proxy_ips="127.0.0.1")
    proxied = _request(headers={"x-real-ip": "203.0.113.9"}, client=("127.0.0.1", 50000))
    assert resolve_client_ip(proxied, settings) == "203.0.113.9"

    direct = _request(headers={"x-real-ip": "203.0.113.9"}, client=("198.51.100.5", 50000))
    assert resolve_client_ip(direct, settings) == "198.51.100.5"


def test_client_ip_rejects_invalid_forwarded_value() -> None:
    settings = Settings(trusted_proxy_ips="127.0.0.1")
    request = _request(headers={"x-real-ip": "khong-phai-ip"}, client=("127.0.0.1", 50000))
    assert resolve_client_ip(request, settings) == "127.0.0.1"


def test_client_ip_hash_is_stable_and_keyed_by_settings_key() -> None:
    first = Settings(settings_key="khoa-a")
    second = Settings(settings_key="khoa-b")
    assert client_ip_hash("203.0.113.9", first) == client_ip_hash("203.0.113.9", first)
    assert client_ip_hash("203.0.113.9", first) != client_ip_hash("203.0.113.10", first)
    assert client_ip_hash("203.0.113.9", first) != client_ip_hash("203.0.113.9", second)
