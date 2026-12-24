"""CopilotBudgetGuard: trần cứng 2,00 USD/tháng, fail-closed cho mọi HTTP attempt (ADR-0015 §3).

Độc lập hoàn toàn với `budget_days` của Chat. Guard tính cận trên chi phí từ
`provider.max_price` tường minh + trần `max_tokens` + kích thước payload UTF-8, đặt giữ
nguyên tử trong PostgreSQL theo tháng `Asia/Ho_Chi_Minh`, và quyết toán bảo thủ 100%
khoản đặt giữ khi thiếu `usage.cost`, timeout/đứt mạng sau `dispatched` hoặc crash.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo

from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import (
    COPILOT_MAX_TOKENS_AGENT,
    COPILOT_MAX_TOKENS_COMPANION,
    COPILOT_MAX_TOKENS_WORKFLOW,
    COPILOT_MONTHLY_BUDGET_LIMIT_USD,
    COPILOT_MONTHLY_WARNING_USD,
    PipelineConfig,
    Settings,
)
from traffic_law_chatbot.db import copilot_budget as budget_repo
from traffic_law_chatbot.providers.ports import ProviderMaxPrice, ProviderRouting
from traffic_law_chatbot.security.clock import Clock

COPILOT_MONTHLY_BUDGET_USD = COPILOT_MONTHLY_BUDGET_LIMIT_USD
COPILOT_BUDGET_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_TOKENS_BY_KIND: dict[str, int] = {
    "agent": COPILOT_MAX_TOKENS_AGENT,
    "workflow": COPILOT_MAX_TOKENS_WORKFLOW,
    "companion": COPILOT_MAX_TOKENS_COMPANION,
}

_MONEY_QUANTUM = Decimal("0.000001")
_ONE_MILLION = Decimal(1_000_000)
CallKind = Literal["agent", "workflow", "companion"]
OwnerKind = Literal["run_call", "companion_call", "eval_call"]


class CopilotBudgetError(RuntimeError):
    """Lỗi ngân sách Copilot kèm `reason` ổn định."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CopilotBudgetExceeded(CopilotBudgetError):
    def __init__(self, status: CopilotBudgetStatus | None = None, amount_usd: Decimal | None = None) -> None:
        super().__init__("ngan_sach_copilot_het")
        self.status = status
        self.amount_usd = amount_usd


class CopilotCostBoundUnavailable(CopilotBudgetError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("khong_xac_dinh_duoc_can_tren_chi_phi")
        self.detail = detail


class CopilotPayloadTooLarge(CopilotBudgetError):
    def __init__(self, actual_bytes: int, limit_bytes: int) -> None:
        super().__init__("payload_vuot_tran_utf8")
        self.actual_bytes = actual_bytes
        self.limit_bytes = limit_bytes


class CopilotMaxTokensExceeded(CopilotBudgetError):
    def __init__(self, max_tokens: int, ceiling: int) -> None:
        super().__init__("max_tokens_vuot_tran")
        self.max_tokens = max_tokens
        self.ceiling = ceiling


class CopilotReservationStateError(CopilotBudgetError):
    def __init__(self, reservation_id: int) -> None:
        super().__init__("dat_gi_khong_hop_le")
        self.reservation_id = reservation_id


# Tên tương thích với hợp đồng Ticket 07 đã công bố trước khi tên lớp này chốt.
CopilotBudgetPayloadTooLarge = CopilotPayloadTooLarge


@dataclass(frozen=True, slots=True)
class CostBound:
    prompt_tokens_upper: int
    max_completion_tokens: int
    prompt_price_per_mtok: Decimal
    completion_price_per_mtok: Decimal
    amount_usd: Decimal


@dataclass(frozen=True, slots=True)
class CopilotBudgetStatus:
    month: str
    spent_usd: Decimal
    reserved_usd: Decimal
    limit_usd: Decimal
    warning_usd: Decimal
    remaining_usd: Decimal
    warning_active: bool


@dataclass(frozen=True, slots=True)
class BudgetGrant:
    reservation_id: int
    month: str
    amount_usd: Decimal
    cost_bound: CostBound
    status: CopilotBudgetStatus


def _money(value: Decimal | float) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"số tiền không hợp lệ: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"số tiền không hữu hạn: {value!r}")
    return amount.quantize(_MONEY_QUANTUM, rounding=ROUND_CEILING)


def _positive_price(value: object, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise CopilotCostBoundUnavailable(f"provider.max_price.{label} không phải số")
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    if not amount.is_finite() or amount <= 0:
        raise CopilotCostBoundUnavailable(f"provider.max_price.{label} phải > 0")
    return amount


def month_for_clock(clock: Clock, tz: ZoneInfo = COPILOT_BUDGET_TIMEZONE) -> str:
    return clock.now().astimezone(tz).strftime("%Y-%m")


def payload_utf8_bytes(payload: Mapping[str, object]) -> int:
    """Kích thước JSON UTF-8 thực tế sắp gửi (dùng separators mặc định như httpx)."""
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return len(serialized)


payload_utf8_bytes_count = payload_utf8_bytes


def amount_for_bound(
    *,
    prompt_tokens_upper: int,
    max_tokens: int,
    prompt_price_per_mtok: Decimal | float,
    completion_price_per_mtok: Decimal | float,
) -> Decimal:
    """Chi phí cận trên làm tròn LÊN tới 0.000001 USD."""
    prompt_price = (
        prompt_price_per_mtok
        if isinstance(prompt_price_per_mtok, Decimal)
        else Decimal(str(prompt_price_per_mtok))
    )
    completion_price = (
        completion_price_per_mtok
        if isinstance(completion_price_per_mtok, Decimal)
        else Decimal(str(completion_price_per_mtok))
    )
    raw = (
        Decimal(max(prompt_tokens_upper, 0)) * prompt_price
        + Decimal(max(max_tokens, 0)) * completion_price
    ) / _ONE_MILLION
    amount = raw.quantize(_MONEY_QUANTUM, rounding=ROUND_CEILING)
    return amount if amount > 0 else _MONEY_QUANTUM


class CopilotBudgetGuard:
    """Áp trần ngân sách tháng và đặt giữ nguyên tử cho từng attempt gọi OpenRouter."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        pipeline_config: PipelineConfig,
        settings: Settings,
        clock: Clock,
    ) -> None:
        self._pool = pool
        self._config = pipeline_config
        self._settings = settings
        self._clock = clock
        self._limit = _money(settings.copilot_monthly_budget_usd)
        if self._limit <= 0 or self._limit > COPILOT_MONTHLY_BUDGET_LIMIT_USD:
            raise ValueError(
                f"COPILOT_MONTHLY_BUDGET_USD={settings.copilot_monthly_budget_usd} vượt trần hợp đồng "
                f"{COPILOT_MONTHLY_BUDGET_LIMIT_USD}"
            )
        # Mặc định 2.00 -> cảnh báo 1.60; hạ trần vận hành thì cảnh báo theo 80% trần đó.
        self._warning = min(COPILOT_MONTHLY_WARNING_USD, self._limit * Decimal("0.80"))

    @property
    def limit_usd(self) -> Decimal:
        return self._limit

    @property
    def warning_usd(self) -> Decimal:
        return self._warning

    def current_month(self) -> str:
        return month_for_clock(self._clock, COPILOT_BUDGET_TIMEZONE)

    def _status_from_row(self, month: str, spent_usd: Decimal, reserved_usd: Decimal) -> CopilotBudgetStatus:
        spent = _money(spent_usd)
        reserved = _money(reserved_usd)
        committed = spent + reserved
        remaining = self._limit - committed
        if remaining < 0:
            remaining = Decimal("0.000000")
        return CopilotBudgetStatus(
            month=month,
            spent_usd=spent,
            reserved_usd=reserved,
            limit_usd=self._limit,
            warning_usd=self._warning,
            remaining_usd=remaining,
            warning_active=committed >= self._warning,
        )

    async def status(self) -> CopilotBudgetStatus:
        month = self.current_month()
        row = await budget_repo.get_month_budget(self._pool, month)
        return self._status_from_row(month, row.spent_usd, row.reserved_usd)

    def _token_ceiling(self, call_kind: CallKind) -> int:
        if call_kind not in MAX_TOKENS_BY_KIND:
            raise ValueError(f"call_kind không hợp lệ: {call_kind!r}")
        return int(getattr(self._config.copilot, f"max_tokens_{call_kind}"))

    def default_provider_routing(self) -> ProviderRouting:
        """Routing lấy từ cấu hình `[copilot]` đã xác minh giá (dùng cho adapter wiring)."""
        copilot = self._config.copilot
        return ProviderRouting(
            max_price=ProviderMaxPrice(
                prompt=copilot.provider_max_price_prompt,
                completion=copilot.provider_max_price_completion,
            ),
            allow_fallbacks=copilot.allow_fallbacks,
        )

    @property
    def configured_model(self) -> str:
        return self._settings.copilot_model

    def cost_bound(
        self,
        *,
        model: str,
        payload: Mapping[str, object] | None = None,
        payload_utf8_bytes: int | None = None,
        max_tokens: int,
        call_kind: CallKind,
        provider: ProviderRouting | None,
    ) -> CostBound:
        """Xác định cận trên chi phí trước khi gọi; thiếu dữ liệu tin cậy thì từ chối."""
        ceiling = self._token_ceiling(call_kind)
        if max_tokens <= 0 or max_tokens > ceiling:
            raise CopilotMaxTokensExceeded(max_tokens, ceiling)
        if model != self._settings.copilot_model:
            raise CopilotCostBoundUnavailable("model khác model Copilot đã xác minh giá")
        if provider is None or provider.max_price is None:
            raise CopilotCostBoundUnavailable("thiếu provider.max_price tường minh")
        if not isinstance(provider.allow_fallbacks, bool):
            raise CopilotCostBoundUnavailable("thiếu cờ allow_fallbacks tường minh")
        prompt_price = _positive_price(provider.max_price.prompt, "prompt")
        completion_price = _positive_price(provider.max_price.completion, "completion")

        measured_bytes: int | None = None
        if payload is not None:
            measured_bytes = payload_utf8_bytes_count(payload)
        if payload_utf8_bytes is not None:
            if payload_utf8_bytes < 0:
                raise ValueError("payload_utf8_bytes phải >= 0")
            measured_bytes = payload_utf8_bytes if measured_bytes is None else max(measured_bytes, payload_utf8_bytes)
        if measured_bytes is None:
            raise ValueError("cần payload hoặc payload_utf8_bytes để xác định cận trên chi phí")
        limit_bytes = self._config.copilot.max_payload_utf8_bytes
        if measured_bytes > limit_bytes:
            raise CopilotPayloadTooLarge(measured_bytes, limit_bytes)
        prompt_tokens_upper = measured_bytes + self._config.copilot.template_overhead_tokens
        amount = amount_for_bound(
            prompt_tokens_upper=prompt_tokens_upper,
            max_tokens=max_tokens,
            prompt_price_per_mtok=prompt_price,
            completion_price_per_mtok=completion_price,
        )
        return CostBound(
            prompt_tokens_upper=prompt_tokens_upper,
            max_completion_tokens=max_tokens,
            prompt_price_per_mtok=prompt_price,
            completion_price_per_mtok=completion_price,
            amount_usd=amount,
        )

    async def reserve_call(
        self,
        *,
        owner_kind: OwnerKind,
        call_kind: CallKind,
        model: str,
        payload: Mapping[str, object] | None = None,
        payload_utf8_bytes: int | None = None,
        max_tokens: int,
        provider: ProviderRouting | None,
        run_id: int | None = None,
        step_seq: int | None = None,
        attempt: int | None = None,
        companion_turn_id: str | None = None,
        eval_call_key: str | None = None,
    ) -> BudgetGrant:
        """Đặt giữ nguyên tử cho một HTTP attempt; không còn chỗ thì chặn trước HTTP."""
        bound = self.cost_bound(
            model=model,
            payload=payload,
            payload_utf8_bytes=payload_utf8_bytes,
            max_tokens=max_tokens,
            call_kind=call_kind,
            provider=provider,
        )
        month = self.current_month()
        reservation_id = await budget_repo.reserve_call(
            self._pool,
            month=month,
            owner_kind=owner_kind,
            amount_usd=bound.amount_usd,
            limit_usd=self._limit,
            run_id=run_id,
            step_seq=step_seq,
            attempt=attempt,
            companion_turn_id=companion_turn_id,
            eval_call_key=eval_call_key,
        )
        if reservation_id is None:
            current = await self.status()
            raise CopilotBudgetExceeded(current, bound.amount_usd)
        row = await budget_repo.get_month_budget(self._pool, month)
        status = self._status_from_row(month, row.spent_usd, row.reserved_usd)
        return BudgetGrant(
            reservation_id=int(reservation_id),
            month=month,
            amount_usd=bound.amount_usd,
            cost_bound=bound,
            status=status,
        )

    async def mark_dispatched(self, reservation_id: int) -> None:
        transitioned = await budget_repo.mark_dispatched(self._pool, reservation_id)
        if not transitioned:
            raise CopilotReservationStateError(reservation_id)

    async def settle(
        self,
        reservation_id: int,
        *,
        actual_cost_usd: Decimal | float | None = None,
        cost_unknown: bool = False,
        uncertain: bool = False,
    ) -> bool:
        """Quyết toán vào đúng `reservation.month`; thiếu giá/timeout/crash thu 100% khoản giữ."""
        if uncertain:
            return bool(await budget_repo.settle_uncertain(self._pool, reservation_id))
        return bool(
            await budget_repo.settle_completed(
                self._pool,
                reservation_id,
                actual_usd=actual_cost_usd,
                cost_unknown=cost_unknown,
            )
        )

    async def settle_uncertain(self, reservation_id: int) -> bool:
        return bool(await budget_repo.settle_uncertain(self._pool, reservation_id))

    async def reconcile_uncertain_crashes(self, reservation_ids: Sequence[int]) -> int:
        """Đối soát các reservation mồ côi sau khởi động lại, idempotent."""
        settled = 0
        for reservation_id in reservation_ids:
            if await self.settle_uncertain(int(reservation_id)):
                settled += 1
        return settled
