"""Hợp đồng trao đổi token OAuth 2.1: form body, PKCE S256 và ngữ cảnh access token (T10)."""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import parse_qsl

OAUTH_ACCESS_TTL = timedelta(hours=1)
MAX_OAUTH_TOKEN_BODY_BYTES = 8 * 1024
MAX_OAUTH_TOKEN_PARAM_CHARS = 2048
MIN_OAUTH_PKCE_VERIFIER_CHARS = 43
MAX_OAUTH_PKCE_VERIFIER_CHARS = 128
OAUTH_PKCE_VERIFIER_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
OAUTH_TOKEN_GRANT_TYPES = frozenset({"authorization_code", "refresh_token"})


class OAuthTokenError(ValueError):
    """Lỗi chuẩn OAuth tại token endpoint; tầng HTTP đổi thành JSON 400 kèm mã lỗi."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


class OAuthAccessInsufficientScope(Exception):
    """Access token hợp lệ nhưng grant thiếu scope `mcp:read`; tầng HTTP trả 403."""


@dataclass(frozen=True, slots=True)
class OAuthTokenPair:
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int
    scope: str
    grant_id: int
    account_id: int


@dataclass(frozen=True, slots=True)
class OAuthAccessContext:
    token_id: int
    grant_id: int
    account_id: int
    client_id: str
    scope: str
    resource: str


def parse_token_form(body: bytes) -> dict[str, str]:
    """Chỉ nhận form-urlencoded, từ chối body rỗng, khoá trùng/rỗng hoặc giá trị quá dài."""
    try:
        raw = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OAuthTokenError("invalid_request", "Nội dung yêu cầu token không phải UTF-8 hợp lệ") from exc
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, errors="strict")
    except (ValueError, UnicodeError) as exc:
        raise OAuthTokenError("invalid_request", "Form body không hợp lệ hoặc mơ hồ") from exc
    if not pairs:
        raise OAuthTokenError("invalid_request", "Thiếu tham số yêu cầu token")
    parsed: dict[str, str] = {}
    for key, value in pairs:
        if (
            not key
            or key in parsed
            or len(key) > 64
            or len(value) > MAX_OAUTH_TOKEN_PARAM_CHARS
        ):
            raise OAuthTokenError("invalid_request", "Tham số yêu cầu token bị trùng, rỗng hoặc quá dài")
        parsed[key] = value
    return parsed


def pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def verify_pkce(verifier: str, challenge: str) -> bool:
    if not MIN_OAUTH_PKCE_VERIFIER_CHARS <= len(verifier) <= MAX_OAUTH_PKCE_VERIFIER_CHARS:
        return False
    if any(char not in OAUTH_PKCE_VERIFIER_ALPHABET for char in verifier):
        return False
    return hmac.compare_digest(pkce_s256(verifier), challenge)
