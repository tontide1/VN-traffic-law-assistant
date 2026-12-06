"""Kiểm `Origin`/`Referer` cho request ghi, chống CSRF (ADR-0008)."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.requests import Request

from traffic_law_chatbot.config import Settings

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ORIGIN_MISMATCH_CODE = "origin_khong_hop_le"


def _origin(value: str) -> str | None:
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def enforce_origin(request: Request, settings: Settings) -> None:
    if request.method.upper() in SAFE_METHODS:
        return
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        # Dev chạy HTTP không có Origin (curl/test) vẫn cho qua; production bắt buộc.
        if settings.cookie_secure:
            raise HTTPException(status_code=403, detail=ORIGIN_MISMATCH_CODE)
        return
    origin = _origin(source)
    allowed = {_origin(item) for item in settings.allowed_origins_list}
    if origin is None or origin not in allowed:
        raise HTTPException(status_code=403, detail=ORIGIN_MISMATCH_CODE)
