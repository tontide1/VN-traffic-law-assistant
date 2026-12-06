"""Sinh token phiên, băm SHA-256 và helper cookie `tlc_session` (ADR-0008)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from starlette.responses import Response

from traffic_law_chatbot.config import USER_SESSION_TTL_DAYS, Settings
from traffic_law_chatbot.security.clock import Clock

SESSION_COOKIE_NAME = "tlc_session"
USER_SCOPE = "user"
ADMIN_SCOPE = "admin"
SESSION_TOKEN_BYTES = 32
SESSION_MAX_AGE_SECONDS = USER_SESSION_TTL_DAYS * 24 * 60 * 60


def generate_session_token() -> str:
    return secrets.token_urlsafe(SESSION_TOKEN_BYTES)


def hash_session_token(token: str) -> str:
    """Server chỉ lưu bản băm hex; token gốc chỉ nằm trong cookie của người dùng."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_expiry(clock: Clock) -> datetime:
    return clock.now() + timedelta(days=USER_SESSION_TTL_DAYS)


def set_session_cookie(
    response: Response,
    token: str,
    settings: Settings,
    *,
    name: str = SESSION_COOKIE_NAME,
    path: str = "/",
    max_age: int = SESSION_MAX_AGE_SECONDS,
) -> None:
    response.set_cookie(
        name,
        token,
        max_age=max_age,
        path=path,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(
    response: Response,
    settings: Settings,
    *,
    name: str = SESSION_COOKIE_NAME,
    path: str = "/",
) -> None:
    response.delete_cookie(
        name,
        path=path,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def cleared_session_cookie_header(
    settings: Settings,
    *,
    name: str = SESSION_COOKIE_NAME,
    path: str = "/",
) -> str:
    """Header `Set-Cookie` xoá phiên để gắn vào lỗi 401 từ dependency."""
    response = Response()
    clear_session_cookie(response, settings, name=name, path=path)
    return response.headers["set-cookie"]
