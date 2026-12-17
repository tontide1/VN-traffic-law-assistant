"""Thực thi công cụ MCP Chặng 1: admission, hạn mức, đồng thời, deadline và chốt sổ."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from starlette.requests import Request

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.db.mcp_calls import McpCallRepository
from traffic_law_chatbot.mcp.envelope import build_tool_result, error_result
from traffic_law_chatbot.oauth.tokens import OAuthAccessContext
from traffic_law_chatbot.security.client_ip import client_ip_hash, resolve_client_ip
from traffic_law_chatbot.security.clock import Clock

LOGGER = logging.getLogger(__name__)
MAX_CONCURRENT_MCP_PER_PRINCIPAL = 3
PRINCIPAL_KIND_ACCOUNT = "account"
PRINCIPAL_KIND_IP = "ip"
PRINCIPAL_KIND_STATIC_TOKEN = "static_token"


@dataclass(frozen=True, slots=True)
class McpPrincipal:
    kind: str
    key: str
    account_id: int | None
    client_ip_hash: str

    @classmethod
    def for_account(cls, *, account_id: int, client_ip_hash: str) -> McpPrincipal:
        return cls(
            kind=PRINCIPAL_KIND_ACCOUNT,
            key=f"{PRINCIPAL_KIND_ACCOUNT}:{account_id}",
            account_id=account_id,
            client_ip_hash=client_ip_hash,
        )


@dataclass(frozen=True, slots=True)
class AdmissionGrant:
    call_id: int


@dataclass(frozen=True, slots=True)
class AdmissionRefusal:
    error_code: str
    message: str


class McpInputError(ValueError):
    """Tham số công cụ sai: trả `invalid_input` và không tiêu hạn mức/ghi `mcp_calls`."""


@dataclass
class McpCallProgress:
    """Tiến độ của một lượt gọi để chốt sổ kể cả khi công cụ bị huỷ/timeout giữa chừng."""

    call_id: int | None = None
    rerank_used: bool = False
    degraded: bool = False
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class McpToolOutcome:
    payload: dict[str, object]
    content: str
    warnings: tuple[str, ...] = ()
    rerank_used: bool = False
    degraded: bool = False
    cost_usd: float = 0.0


class McpLimits:
    """Trần đồng thời toàn cục + tối đa 3 slot/principal + khoá quota theo principal trong RAM."""

    def __init__(self, *, max_global: int, max_per_principal: int = MAX_CONCURRENT_MCP_PER_PRINCIPAL) -> None:
        if max_global < 1:
            raise ValueError("max_concurrent_mcp phải >= 1")
        if max_per_principal < 1:
            raise ValueError("max_per_principal phải >= 1")
        self._semaphore = asyncio.Semaphore(max_global)
        self._max_per_principal = max_per_principal
        self._active: dict[str, int] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def acquire(self, principal_key: str, *, timeout: float) -> bool:
        if self._active.get(principal_key, 0) >= self._max_per_principal:
            return False
        try:
            if timeout <= 0:
                if self._semaphore.locked():
                    return False
                await self._semaphore.acquire()
            else:
                await asyncio.wait_for(self._semaphore.acquire(), timeout=timeout)
        except TimeoutError:
            return False
        if self._active.get(principal_key, 0) >= self._max_per_principal:
            self._semaphore.release()
            return False
        self._active[principal_key] = self._active.get(principal_key, 0) + 1
        return True

    def release(self, principal_key: str) -> None:
        active = self._active.get(principal_key, 0)
        if active <= 0:
            return
        if active > 1:
            self._active[principal_key] = active - 1
        else:
            self._active.pop(principal_key, None)
        self._semaphore.release()
        lock = self._locks.get(principal_key)
        if active == 1 and lock is not None and not lock.locked():
            self._locks.pop(principal_key, None)

    def quota_lock(self, principal_key: str) -> asyncio.Lock:
        lock = self._locks.get(principal_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[principal_key] = lock
        return lock


def resolve_mcp_principal(request: Request, settings: Settings) -> McpPrincipal:
    ip_hash = client_ip_hash(resolve_client_ip(request, settings), settings)
    if settings.mcp_auth_mode == PRINCIPAL_KIND_STATIC_TOKEN:
        return McpPrincipal(
            kind=PRINCIPAL_KIND_STATIC_TOKEN,
            key=f"{PRINCIPAL_KIND_STATIC_TOKEN}:{ip_hash}",
            account_id=None,
            client_ip_hash=ip_hash,
        )
    if settings.mcp_auth_mode == "none":
        return McpPrincipal(
            kind=PRINCIPAL_KIND_IP,
            key=f"{PRINCIPAL_KIND_IP}:{ip_hash}",
            account_id=None,
            client_ip_hash=ip_hash,
        )
    if settings.mcp_auth_mode == "oauth":
        access = getattr(request.state, "mcp_oauth_access", None)
        if not isinstance(access, OAuthAccessContext):
            raise RuntimeError("yêu cầu MCP thiếu ngữ cảnh xác thực OAuth")
        return McpPrincipal.for_account(account_id=access.account_id, client_ip_hash=ip_hash)
    raise RuntimeError(f"chế độ xác thực MCP chưa hỗ trợ: {settings.mcp_auth_mode}")


def request_from_context(ctx: Context) -> Request:
    request = ctx.request_context.request
    if not isinstance(request, Request):
        raise RuntimeError("công cụ MCP thiếu HTTP request context")
    return request


class McpAdmission:
    """Kiểm hạn mức nguyên tử (khoá theo principal + đếm DB + chèn `running`) và dọn mồ côi."""

    def __init__(
        self,
        *,
        settings: Settings,
        pipeline: PipelineConfig,
        call_repository: McpCallRepository,
        limits: McpLimits,
        clock: Clock,
    ) -> None:
        self._settings = settings
        self._pipeline = pipeline
        self._calls = call_repository
        self._limits = limits
        self._clock = clock
        self._timezone = ZoneInfo(settings.app_timezone)

    async def acquire_slot(self, principal: McpPrincipal) -> bool:
        return await self._limits.acquire(principal.key, timeout=self._pipeline.mcp.slot_timeout_seconds)

    def release_slot(self, principal: McpPrincipal) -> None:
        self._limits.release(principal.key)

    async def admit(self, principal: McpPrincipal, *, tool_name: str) -> AdmissionGrant | AdmissionRefusal:
        try:
            async with asyncio.timeout(self._pipeline.mcp.db_timeout_seconds):
                async with self._limits.quota_lock(principal.key):
                    now = self._clock.now()
                    used, limit = await self._used_and_limit(principal, now=now)
                    if used >= limit:
                        return AdmissionRefusal(
                            error_code="rate_limited",
                            message="Vượt hạn mức sử dụng MCP; thử lại sau.",
                        )
                    call_id = await self._calls.begin_call(
                        principal_kind=principal.kind,
                        account_id=principal.account_id,
                        client_ip_hash=principal.client_ip_hash,
                        tool_name=tool_name,
                        created_at=now,
                    )
                    return AdmissionGrant(call_id=call_id)
        except TimeoutError:
            return AdmissionRefusal(
                error_code="timeout",
                message="Hết thời gian chờ cơ sở dữ liệu MCP.",
            )
        except Exception:
            LOGGER.exception("ghi nhận admission MCP thất bại")
            return AdmissionRefusal(
                error_code="internal_error",
                message="Không thể ghi nhận lượt gọi MCP.",
            )

    async def _used_and_limit(self, principal: McpPrincipal, *, now) -> tuple[int, int]:
        if principal.kind == PRINCIPAL_KIND_ACCOUNT:
            if principal.account_id is None:
                raise ValueError("principal tài khoản thiếu account_id")
            used = await self._calls.count_account_calls(
                account_id=principal.account_id,
                now=now,
                tz=self._timezone,
            )
            return used, self._settings.mcp_account_daily_quota
        used = await self._calls.count_ip_calls(ip_hash=principal.client_ip_hash, now=now)
        return used, self._settings.mcp_ip_hourly_quota

    async def finalize_call(
        self,
        call_id: int,
        *,
        status: str,
        error_code: str | None,
        rerank_used: bool,
        degraded: bool,
        cost_usd: float,
        latency_ms: int,
    ) -> None:
        try:
            async with asyncio.timeout(self._pipeline.mcp.db_timeout_seconds):
                await self._calls.finalize_call(
                    call_id,
                    status=status,
                    error_code=error_code,
                    rerank_used=rerank_used,
                    degraded=degraded,
                    cost_usd=cost_usd,
                    latency_ms=latency_ms,
                )
        except TimeoutError:
            LOGGER.error("chốt sổ mcp_call id=%s quá hạn DB; dựa vào dọn mồ côi", call_id)

    async def cleanup_orphans(self, *, older_than_seconds: int) -> int:
        return await self._calls.cleanup_orphans(now=self._clock.now(), older_than_seconds=older_than_seconds)


async def finalize_call_shielded(coro: Awaitable[None]) -> None:
    """Chờ chốt sổ xong kể cả khi task bị huỷ; lỗi ghi log không che kết quả/lỗi gốc."""
    task = asyncio.ensure_future(coro)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            LOGGER.error("chốt sổ Lượt gọi MCP thất bại", exc_info=exc)
        raise
    except Exception:
        LOGGER.exception("chốt sổ Lượt gọi MCP thất bại")


class McpToolExecutor:
    """Điều phối chung mọi tool: validate → slot → quota/log → deadline → chốt sổ."""

    def __init__(
        self,
        *,
        settings: Settings,
        pipeline: PipelineConfig,
        admission: McpAdmission,
    ) -> None:
        self._settings = settings
        self._pipeline = pipeline
        self._admission = admission

    async def run(
        self,
        *,
        tool_name: str,
        ctx: Context,
        guard: Callable[[], None],
        invoke: Callable[[], Awaitable[McpToolOutcome]],
    ) -> CallToolResult:
        request = request_from_context(ctx)
        started = time.monotonic()
        deadline = started + self._pipeline.mcp.call_deadline_seconds
        progress = McpCallProgress()
        request.state.mcp_progress = progress
        try:
            guard()
        except McpInputError as exc:
            return error_result(tool=tool_name, code="invalid_input", message=str(exc))

        principal = resolve_mcp_principal(request, self._settings)
        if not await self._admission.acquire_slot(principal):
            return error_result(
                tool=tool_name,
                code="rate_limited",
                message="Hệ thống MCP đang bận; thử lại sau.",
            )

        call_id: int | None = None
        status = "error"
        error_code: str | None = "internal_error"
        outcome: McpToolOutcome | None = None
        try:
            admission = await self._admission.admit(principal, tool_name=tool_name)
            if isinstance(admission, AdmissionRefusal):
                error_code = admission.error_code
                return error_result(tool=tool_name, code=admission.error_code, message=admission.message)
            call_id = admission.call_id
            progress.call_id = call_id
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    outcome = await invoke()
            except TimeoutError:
                status = "error"
                error_code = "timeout"
                return error_result(
                    tool=tool_name,
                    code="timeout",
                    message="Hết thời gian xử lý công cụ MCP.",
                )
            except Exception:
                LOGGER.exception("công cụ MCP %s xử lý lỗi", tool_name)
                status = "error"
                error_code = "internal_error"
                return error_result(
                    tool=tool_name,
                    code="internal_error",
                    message="Lỗi nội bộ khi xử lý công cụ MCP.",
                )
            status = "ok"
            error_code = None
            return build_tool_result(
                tool=tool_name,
                structured=outcome.payload,
                content=outcome.content,
                warnings=outcome.warnings,
            )
        except asyncio.CancelledError:
            status = "cancelled"
            error_code = "cancelled"
            raise
        finally:
            try:
                if call_id is not None:
                    latency_ms = max(0, int((time.monotonic() - started) * 1000))
                    fields = outcome if status == "ok" and outcome is not None else None
                    await finalize_call_shielded(
                        self._admission.finalize_call(
                            call_id,
                            status=status,
                            error_code=error_code,
                            rerank_used=fields.rerank_used if fields else progress.rerank_used,
                            degraded=fields.degraded if fields else progress.degraded,
                            cost_usd=fields.cost_usd if fields else progress.cost_usd,
                            latency_ms=latency_ms,
                        )
                    )
            finally:
                self._admission.release_slot(principal)
