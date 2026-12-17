"""Kiểm tham số uỷ quyền OAuth 2.1 và dựng callback consent an toàn (T09, ADR-0011)."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.oauth.metadata import MCP_OAUTH_SCOPE, resource_url

OAUTH_CONSENT_PATH = "/oauth/consent"
OAUTH_CONSENT_LANDING_PATH = "/mcp-consent"
OAUTH_CONSENT_TTL = timedelta(minutes=10)
OAUTH_GRANT_TTL = timedelta(days=30)
OAUTH_CODE_TTL = timedelta(minutes=5)
MAX_OAUTH_CONSENT_BODY_BYTES = 8 * 1024
MAX_OAUTH_REQUEST_ID_CHARS = 512
MAX_OAUTH_NONCE_CHARS = 512
MAX_OAUTH_STATE_CHARS = 512
OAUTH_PKCE_S256_CHALLENGE_CHARS = 43
OAUTH_PKCE_BASE64URL_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)
CONSENT_DECISIONS = frozenset({"allow", "deny"})
CONSENT_DECISION_FIELDS = frozenset({"request_id", "csrf_nonce", "decision"})
RESERVED_CALLBACK_PARAMS = frozenset({"code", "error", "error_description", "state", "iss"})


class OAuthAuthorizeError(ValueError):
    """Lỗi tham số GET /oauth/authorize; tầng HTTP đổi thành JSON 400 hoặc error redirect."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


class OAuthConsentBodyError(ValueError):
    """Lỗi body POST /oauth/authorize; tầng HTTP đổi thành JSON 400 kèm detail hiển thị được."""


@dataclass(frozen=True, slots=True)
class AuthorizeRequest:
    client_id: str
    redirect_uri: str
    resource: str
    scope: str
    code_challenge: str
    state: str | None


@dataclass(frozen=True, slots=True)
class ConsentDecisionBody:
    request_id: str
    csrf_nonce: str
    decision: str


def hash_oauth_secret(value: str) -> str:
    """Server chỉ lưu SHA-256 hex cho request_id, csrf_nonce và authorization code."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def generate_oauth_token() -> str:
    return secrets.token_urlsafe(32)


def parse_strict_query(query_string: str) -> dict[str, str]:
    """Từ chối query trùng khoá/rỗng để tránh diễn giải mơ hồ (parameter pollution)."""
    try:
        pairs = parse_qsl(query_string, keep_blank_values=True, strict_parsing=True, errors="strict")
    except (ValueError, UnicodeError) as exc:
        raise OAuthAuthorizeError("invalid_request", "Query string không hợp lệ hoặc mơ hồ") from exc
    parsed: dict[str, str] = {}
    for key, value in pairs:
        if not key or key in parsed:
            raise OAuthAuthorizeError("invalid_request", "Tham số truy vấn bị trùng hoặc rỗng")
        parsed[key] = value
    return parsed


def validate_state(raw_state: str | None) -> str | None:
    if raw_state is None:
        return None
    if len(raw_state) > MAX_OAUTH_STATE_CHARS or any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw_state):
        raise OAuthAuthorizeError("invalid_request", "state quá dài hoặc chứa ký tự điều khiển")
    return raw_state


def validate_authorize_params(params: dict[str, str], *, settings: Settings) -> AuthorizeRequest:
    client_id = params.get("client_id", "")
    redirect_uri = params.get("redirect_uri", "")
    if not client_id or not redirect_uri:
        raise OAuthAuthorizeError("invalid_request", "Thiếu client_id hoặc redirect_uri")
    response_type = params.get("response_type", "")
    if not response_type:
        raise OAuthAuthorizeError("invalid_request", "Thiếu response_type")
    if response_type != "code":
        raise OAuthAuthorizeError("unsupported_response_type", "Chỉ hỗ trợ response_type=code")
    resource = params.get("resource", "")
    if not resource or resource != resource_url(settings):
        raise OAuthAuthorizeError("invalid_target", "resource không khớp máy chủ tài nguyên MCP")
    scope = _validate_scope(params.get("scope"))
    code_challenge = params.get("code_challenge", "")
    if len(code_challenge) != OAUTH_PKCE_S256_CHALLENGE_CHARS or any(
        char not in OAUTH_PKCE_BASE64URL_ALPHABET for char in code_challenge
    ):
        raise OAuthAuthorizeError("invalid_request", "Thiếu hoặc sai code_challenge PKCE")
    if params.get("code_challenge_method") != "S256":
        raise OAuthAuthorizeError("invalid_request", "Chỉ hỗ trợ PKCE S256")
    return AuthorizeRequest(
        client_id=client_id,
        redirect_uri=redirect_uri,
        resource=resource,
        scope=scope,
        code_challenge=code_challenge,
        state=validate_state(params.get("state")),
    )


def _validate_scope(raw_scope: str | None) -> str:
    if raw_scope is None or not raw_scope.strip():
        return MCP_OAUTH_SCOPE
    scopes = raw_scope.split()
    if scopes != [MCP_OAUTH_SCOPE]:
        raise OAuthAuthorizeError("invalid_scope", f"chỉ hỗ trợ scope {MCP_OAUTH_SCOPE}")
    return MCP_OAUTH_SCOPE


def redirect_host(redirect_uri: str) -> str:
    """Miền callback hiển thị trên màn hình consent; bỏ userinfo nếu có."""
    parts = urlsplit(redirect_uri)
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{parts.port}" if parts.port is not None else host


def ensure_callback_query_unambiguous(redirect_uri: str) -> None:
    """Callback đã đăng ký không được chứa sẵn tham số phản hồi hoặc query trùng khoá."""
    query = urlsplit(redirect_uri).query
    if not query:
        return
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except (ValueError, UnicodeError) as exc:
        raise OAuthAuthorizeError("invalid_request", "redirect_uri có query không hợp lệ") from exc
    keys = [key for key, _ in pairs]
    if any(not key for key in keys) or len(keys) != len(set(keys)):
        raise OAuthAuthorizeError("invalid_request", "redirect_uri có query trùng khoá hoặc rỗng")
    if any(key in RESERVED_CALLBACK_PARAMS for key in keys):
        raise OAuthAuthorizeError("invalid_request", "redirect_uri chứa tham số phản hồi OAuth dành riêng")


def build_callback_url(
    redirect_uri: str,
    *,
    issuer: str,
    state: str | None,
    code: str | None = None,
    error: str | None = None,
) -> str:
    """Ghép tham số phản hồi vào callback đã đăng ký, luôn kèm `iss` theo RFC 9207."""
    ensure_callback_query_unambiguous(redirect_uri)
    params: list[tuple[str, str]] = []
    if code is not None:
        params.append(("code", code))
    if error is not None:
        params.append(("error", error))
    if state is not None:
        params.append(("state", state))
    params.append(("iss", issuer))
    encoded = urlencode(params)
    if "?" not in redirect_uri:
        return f"{redirect_uri}?{encoded}"
    before, after = redirect_uri.split("?", 1)
    if not after:
        return f"{before}?{encoded}"
    if after.endswith("&"):
        return f"{redirect_uri}{encoded}"
    return f"{redirect_uri}&{encoded}"


def parse_consent_decision_body(body: bytes) -> ConsentDecisionBody:
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_reject_duplicate_object_keys)
    except (UnicodeDecodeError, ValueError) as exc:
        raise OAuthConsentBodyError("Dữ liệu quyết định không hợp lệ") from exc
    if not isinstance(payload, dict) or set(payload) != CONSENT_DECISION_FIELDS:
        raise OAuthConsentBodyError("Dữ liệu quyết định không hợp lệ")
    request_id = payload["request_id"]
    csrf_nonce = payload["csrf_nonce"]
    decision = payload["decision"]
    if not isinstance(request_id, str) or not request_id or len(request_id) > MAX_OAUTH_REQUEST_ID_CHARS:
        raise OAuthConsentBodyError("request_id không hợp lệ")
    if not isinstance(csrf_nonce, str) or not csrf_nonce or len(csrf_nonce) > MAX_OAUTH_NONCE_CHARS:
        raise OAuthConsentBodyError("csrf_nonce không hợp lệ")
    if not isinstance(decision, str) or decision not in CONSENT_DECISIONS:
        raise OAuthConsentBodyError("decision phải là allow hoặc deny")
    return ConsentDecisionBody(request_id=request_id, csrf_nonce=csrf_nonce, decision=decision)


def _reject_duplicate_object_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise OAuthConsentBodyError("Dữ liệu quyết định không hợp lệ")
        result[key] = value
    return result
