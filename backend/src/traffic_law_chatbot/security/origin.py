"""Kiểm `Origin`/`Referer` cho request ghi, chống CSRF (ADR-0008)."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.requests import Request

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.security.sessions import ADMIN_COOKIE_NAME, SESSION_COOKIE_NAME

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ORIGIN_MISMATCH_CODE = "origin_khong_hop_le"


def normalize_origin(value: str) -> str | None:
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def enforce_origin(request: Request, settings: Settings) -> None:
    if request.method.upper() in SAFE_METHODS:
        return
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        # Không có credential thì không có gì để CSRF lợi dụng (curl/test, login chưa có cookie).
        # Có cookie phiên user hoặc admin thì bắt buộc Origin/Referer, độc lập với HTTPS/COOKIE_SECURE.
        if request.cookies.get(SESSION_COOKIE_NAME) or request.cookies.get(ADMIN_COOKIE_NAME):
            raise HTTPException(status_code=403, detail=ORIGIN_MISMATCH_CODE)
        return
    origin = normalize_origin(source)
    allowed = {normalize_origin(item) for item in settings.allowed_origins_list}
    if origin is None or origin not in allowed:
        raise HTTPException(status_code=403, detail=ORIGIN_MISMATCH_CODE)
