"""Biên HTTP `/mcp` Chặng 1: Streamable HTTP stateless qua SDK MCP chính thức."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from traffic_law_chatbot import __version__
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.oauth_tokens import OAuthTokenRepository
from traffic_law_chatbot.mcp.envelope import SCOPE_DESCRIPTION
from traffic_law_chatbot.mcp.execution import McpToolExecutor
from traffic_law_chatbot.mcp.tools import register_tools
from traffic_law_chatbot.oauth.consent import hash_oauth_secret
from traffic_law_chatbot.oauth.metadata import (
    MCP_OAUTH_SCOPE,
    oauth_insufficient_scope_header,
    oauth_www_authenticate_header,
    resource_url,
)
from traffic_law_chatbot.oauth.tokens import OAuthAccessInsufficientScope
from traffic_law_chatbot.security.clock import Clock
from traffic_law_chatbot.security.origin import normalize_origin

LOGGER = logging.getLogger(__name__)

MCP_PATH = "/mcp"
MAX_MCP_REQUEST_BODY_BYTES = 1024 * 1024
LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
PROXY_HEADER_NAMES = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-port",
    "x-forwarded-proto",
    "x-real-ip",
)

ParsedHost = tuple[str, str | None]


class McpRuntime:
    """Dựng MCP server và quản lý session manager stateless theo lifespan của FastAPI."""

    def __init__(self, settings: Settings, *, executor: McpToolExecutor | None = None) -> None:
        self.settings = settings
        self.server = MCPServer(
            name="traffic-law-chatbot",
            version=__version__,
            instructions=SCOPE_DESCRIPTION,
        )
        if executor is not None:
            register_tools(self.server, executor)
        self.session_manager: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        # Tự kiểm Host/Origin tại biên để trả đúng 403 thay vì 421 của transport mặc định.
        self.server.streamable_http_app(
            json_response=True,
            stateless_http=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            max_request_body_size=MAX_MCP_REQUEST_BODY_BYTES,
        )
        manager = self.server.session_manager
        self.session_manager = manager
        try:
            async with manager.run():
                yield
        finally:
            self.session_manager = None


def _parse_host(value: str) -> ParsedHost | None:
    raw = value.strip().lower()
    if not raw or any(char in raw for char in "/@\\ "):
        return None
    if raw == "::1":
        return "::1", None
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return None
        host = raw[1:end]
        rest = raw[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        return _with_port(host, rest[1:])
    if raw.count(":") > 1:
        return None
    if ":" in raw:
        host, _, port = raw.partition(":")
        return _with_port(host, port)
    return raw, None


def _with_port(host: str, port: str) -> ParsedHost | None:
    if not host or not port.isdigit() or not 0 < int(port) <= 65535:
        return None
    return host, str(int(port))


def _is_loopback_hostname(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _allowed_host_entries(settings: Settings) -> tuple[ParsedHost, ...]:
    if settings.mcp_allowed_hosts_list:
        entries = [_parse_host(item) for item in settings.mcp_allowed_hosts_list]
        return tuple(entry for entry in entries if entry is not None)
    return (("localhost", None), ("127.0.0.1", None), ("::1", None))


def _host_allowed(request_host: ParsedHost, settings: Settings) -> bool:
    hostname, port = request_host
    if settings.mcp_auth_mode == "none" and not _is_loopback_hostname(hostname):
        return False
    for allowed_host, allowed_port in _allowed_host_entries(settings):
        if hostname != allowed_host:
            continue
        if allowed_port is None or allowed_port == port or (port is None and allowed_port in {"80", "443"}):
            return True
    return False


def _origin_port(parts, scheme: str) -> int | None:
    try:
        port = parts.port
    except ValueError:
        return None
    if port is not None:
        return port
    if scheme == "http":
        return 80
    if scheme == "https":
        return 443
    return None


def _origin_matches_host(origin: str, request_host: ParsedHost) -> bool:
    parts = urlsplit(origin)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    host_name, host_port = request_host
    if hostname != host_name:
        return False
    origin_port = _origin_port(parts, scheme)
    if origin_port is None:
        return False
    default_host_port = 443 if scheme == "https" else 80
    effective_host_port = int(host_port) if host_port is not None else default_host_port
    return origin_port == effective_host_port


def _origin_allowed(origin_header: str, request_host: ParsedHost, settings: Settings) -> bool:
    normalized = normalize_origin(origin_header)
    if normalized is None:
        return False
    parts = urlsplit(normalized)
    if parts.scheme not in {"http", "https"}:
        return False
    allowed = {item for item in (normalize_origin(raw) for raw in settings.allowed_origins_list) if item is not None}
    if settings.mcp_auth_mode == "none":
        allowed = {
            item
            for item in allowed
            if (urlsplit(item).hostname or "").lower() in LOOPBACK_HOSTNAMES
        }
    if normalized in allowed:
        return True
    return _origin_matches_host(normalized, request_host)


def _client_is_loopback(scope: Scope) -> bool:
    client = scope.get("client")
    if not client:
        return False
    host = client[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _reject(detail: str) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": detail})


def _preflight(request: Request, settings: Settings) -> JSONResponse | None:
    request_host = _parse_host(request.headers.get("host", ""))
    if request_host is None or not _host_allowed(request_host, settings):
        return _reject("mcp_host_khong_hop_le")
    if settings.mcp_auth_mode == "none":
        if not _client_is_loopback(request.scope):
            return _reject("mcp_chi_cho_phep_loopback")
        if any(name in request.headers for name in PROXY_HEADER_NAMES):
            return _reject("mcp_khong_cho_phep_qua_proxy")
    origin_header = request.headers.get("origin")
    if origin_header is not None and not _origin_allowed(origin_header, request_host, settings):
        return _reject("mcp_origin_khong_hop_le")
    return None


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, separator, credentials = header.partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    token = credentials.strip()
    if not token or any(char.isspace() for char in token):
        return None
    return token


def _oauth_unauthorized(settings: Settings) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": "mcp_chua_xac_thuc"},
        headers={"WWW-Authenticate": oauth_www_authenticate_header(settings)},
    )


async def _authenticate(
    request: Request,
    settings: Settings,
    *,
    oauth_tokens: OAuthTokenRepository | None,
    clock: Clock,
) -> JSONResponse | None:
    if settings.mcp_auth_mode == "oauth":
        provided = _bearer_token(request)
        if provided is None:
            return _oauth_unauthorized(settings)
        if oauth_tokens is None:
            return JSONResponse(status_code=503, content={"detail": "mcp_xac_thuc_khong_kha_dung"})
        try:
            access = await oauth_tokens.verify_access_token(
                token_hash=hash_oauth_secret(provided),
                expected_resource=resource_url(settings),
                required_scope=MCP_OAUTH_SCOPE,
                now=clock.now(),
            )
        except OAuthAccessInsufficientScope:
            return JSONResponse(
                status_code=403,
                content={"detail": "mcp_thieu_quyen"},
                headers={"WWW-Authenticate": oauth_insufficient_scope_header(settings)},
            )
        except Exception:
            LOGGER.exception("xác minh access token MCP thất bại")
            return JSONResponse(status_code=503, content={"detail": "mcp_xac_thuc_khong_kha_dung"})
        if access is None:
            return _oauth_unauthorized(settings)
        request.state.mcp_oauth_access = access
        return None
    if settings.mcp_auth_mode != "static_token":
        return None
    provided = _bearer_token(request)
    expected = settings.mcp_static_token.get_secret_value()
    if provided is None or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        return JSONResponse(
            status_code=401,
            content={"detail": "mcp_chua_xac_thuc"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return None


async def _handle_with_disconnect_cancellation(
    manager: StreamableHTTPSessionManager,
    scope: Scope,
    receive: Receive,
    send: Send,
) -> None:
    """Hủy xử lý tool khi client ngắt kết nối giữa chừng (Streamable HTTP stateless)."""
    messages: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
    disconnected = asyncio.Event()

    async def pump_receive() -> None:
        received = 0
        try:
            while True:
                message = await receive()
                await messages.put(message)
                received += len(message.get("body", b""))
                # SDK trả 413 từ khối vượt trần; không đọc tiếp phần còn lại.
                if received > MAX_MCP_REQUEST_BODY_BYTES:
                    return
                if message["type"] == "http.disconnect":
                    disconnected.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            disconnected.set()
            with suppress(Exception):
                await messages.put({"type": "http.disconnect"})

    async def queued_receive() -> Any:
        return await messages.get()

    manager_task = asyncio.create_task(manager.handle_request(scope, queued_receive, send))
    pump_task = asyncio.create_task(pump_receive())

    async def cancel_on_disconnect() -> None:
        await disconnected.wait()
        if not manager_task.done():
            manager_task.cancel()

    watcher_task = asyncio.create_task(cancel_on_disconnect())
    try:
        await manager_task
    except asyncio.CancelledError:
        if not disconnected.is_set():
            raise
    except Exception:
        if not disconnected.is_set():
            raise
    finally:
        if not manager_task.done():
            manager_task.cancel()
        for task in (watcher_task, pump_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(manager_task, watcher_task, pump_task, return_exceptions=True)


class McpBoundary:
    """ASGI endpoint `/mcp`: kiểm biên HTTP rồi giao cho SDK xử lý JSON-RPC."""

    def __init__(
        self,
        runtime: McpRuntime,
        *,
        settings: Settings,
        oauth_tokens: OAuthTokenRepository | None,
        clock: Clock,
    ) -> None:
        self._runtime = runtime
        self._settings = settings
        self._oauth_tokens = oauth_tokens
        self._clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        request = Request(scope, receive)
        rejection = _preflight(request, self._settings)
        if rejection is not None:
            await rejection(scope, receive, send)
            return
        unauthorized = await _authenticate(
            request,
            self._settings,
            oauth_tokens=self._oauth_tokens,
            clock=self._clock,
        )
        if unauthorized is not None:
            await unauthorized(scope, receive, send)
            return
        if request.method != "POST":
            await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            return
        length = request.headers.get("content-length")
        if length is not None:
            try:
                size = int(length)
            except ValueError:
                await Response(status_code=400)(scope, receive, send)
                return
            if size > MAX_MCP_REQUEST_BODY_BYTES:
                await Response(status_code=413)(scope, receive, send)
                return
        manager = self._runtime.session_manager
        if manager is None:
            await Response(status_code=503)(scope, receive, send)
            return
        await _handle_with_disconnect_cancellation(manager, scope, receive, send)
