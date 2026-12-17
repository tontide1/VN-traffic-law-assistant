"""Kiểm hồ sơ Dynamic Client Registration cho public client + PKCE S256."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from traffic_law_chatbot.oauth.metadata import MCP_OAUTH_SCOPE, OAUTH_GRANT_TYPES

MAX_OAUTH_REGISTER_BODY_BYTES = 16 * 1024
MAX_OAUTH_REDIRECT_URIS = 10
MAX_OAUTH_REDIRECT_URI_CHARS = 2048
MAX_OAUTH_CLIENT_NAME_CHARS = 120
DEFAULT_OAUTH_CLIENT_NAME = "Ứng dụng MCP"
MAX_OAUTH_CLIENTS_PER_IP = 10
OAUTH_UNUSED_CLIENT_TTL = timedelta(days=7)
OAUTH_REGISTER_IP_LIMIT = 10
OAUTH_REGISTER_IP_WINDOW = timedelta(hours=1)
LOOPBACK_REDIRECT_HOSTS = frozenset({"localhost", "127.0.0.1"})


class OAuthRegistrationError(ValueError):
    """Lỗi đăng ký client theo mã lỗi DCR; tầng HTTP đổi thành JSON 400."""

    def __init__(self, code: str, description: str) -> None:
        super().__init__(description)
        self.code = code


@dataclass(frozen=True, slots=True)
class ClientRegistration:
    client_name: str
    redirect_uris: tuple[str, ...]


def validate_redirect_uri(uri: object, *, allow_loopback_http: bool) -> str:
    if not isinstance(uri, str):
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uris phải là danh sách chuỗi URI")
    if not uri or len(uri) > MAX_OAUTH_REDIRECT_URI_CHARS:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri rỗng hoặc quá dài")
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in uri):
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri chứa ký tự điều khiển hoặc khoảng trắng")
    if any(char in uri for char in "*#\\"):
        raise OAuthRegistrationError(
            "invalid_redirect_uri",
            "redirect_uri không được chứa wildcard, fragment hoặc backslash",
        )
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError as exc:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri không phải URL hợp lệ") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise OAuthRegistrationError(
            "invalid_redirect_uri",
            "redirect_uri chỉ nhận scheme https hoặc http loopback dev",
        )
    if parts.username is not None or parts.password is not None:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri không được chứa userinfo")
    hostname = (parts.hostname or "").lower()
    if not hostname:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri thiếu host")
    if port is not None and not 0 < port <= 65535:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uri có cổng không hợp lệ")
    if scheme == "http" and (not allow_loopback_http or hostname not in LOOPBACK_REDIRECT_HOSTS):
        raise OAuthRegistrationError(
            "invalid_redirect_uri",
            "redirect_uri phải dùng https, hoặc http://localhost/127.0.0.1 khi bật cờ dev",
        )
    return uri


def validate_redirect_uris(value: object, *, allow_loopback_http: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise OAuthRegistrationError("invalid_redirect_uri", "redirect_uris phải là danh sách không rỗng")
    if len(value) > MAX_OAUTH_REDIRECT_URIS:
        raise OAuthRegistrationError(
            "invalid_redirect_uri",
            f"redirect_uris vượt quá {MAX_OAUTH_REDIRECT_URIS} URI",
        )
    return tuple(validate_redirect_uri(item, allow_loopback_http=allow_loopback_http) for item in value)


def _validate_client_name(payload: dict[str, object]) -> str:
    value = payload.get("client_name")
    if value is None:
        return DEFAULT_OAUTH_CLIENT_NAME
    if not isinstance(value, str):
        raise OAuthRegistrationError("invalid_client_metadata", "client_name phải là chuỗi")
    name = value.strip()
    if not name:
        return DEFAULT_OAUTH_CLIENT_NAME
    if len(name) > MAX_OAUTH_CLIENT_NAME_CHARS or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
        raise OAuthRegistrationError("invalid_client_metadata", "client_name quá dài hoặc chứa ký tự điều khiển")
    return name


def _validate_token_endpoint_auth_method(payload: dict[str, object]) -> str:
    value = payload.get("token_endpoint_auth_method", "none")
    if value != "none":
        raise OAuthRegistrationError(
            "invalid_client_metadata",
            "chỉ hỗ trợ public client với token_endpoint_auth_method='none'",
        )
    return "none"


def _validate_grant_types(payload: dict[str, object]) -> None:
    value = payload.get("grant_types")
    if value is None:
        return
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise OAuthRegistrationError("invalid_client_metadata", "grant_types phải là danh sách chuỗi không rỗng")
    if "authorization_code" not in value or not set(value) <= set(OAUTH_GRANT_TYPES):
        raise OAuthRegistrationError(
            "invalid_client_metadata",
            "chỉ hỗ trợ grant_types authorization_code và refresh_token",
        )


def _validate_response_types(payload: dict[str, object]) -> None:
    value = payload.get("response_types")
    if value is None:
        return
    if not isinstance(value, list) or not value or not all(item == "code" for item in value):
        raise OAuthRegistrationError("invalid_client_metadata", "chỉ hỗ trợ response_types ['code']")


def _validate_scope(payload: dict[str, object]) -> None:
    value = payload.get("scope")
    if value is None:
        return
    if not isinstance(value, str):
        raise OAuthRegistrationError("invalid_client_metadata", "scope phải là chuỗi")
    scopes = value.split()
    if not scopes or any(scope != MCP_OAUTH_SCOPE for scope in scopes):
        raise OAuthRegistrationError("invalid_client_metadata", f"chỉ hỗ trợ scope {MCP_OAUTH_SCOPE}")


def validate_registration_payload(payload: object, *, allow_loopback_http: bool) -> ClientRegistration:
    if not isinstance(payload, dict):
        raise OAuthRegistrationError("invalid_client_metadata", "nội dung đăng ký phải là đối tượng JSON")
    redirect_uris = validate_redirect_uris(payload.get("redirect_uris"), allow_loopback_http=allow_loopback_http)
    _validate_token_endpoint_auth_method(payload)
    _validate_grant_types(payload)
    _validate_response_types(payload)
    _validate_scope(payload)
    return ClientRegistration(client_name=_validate_client_name(payload), redirect_uris=redirect_uris)
