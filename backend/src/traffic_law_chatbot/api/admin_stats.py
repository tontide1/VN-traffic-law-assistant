"""Endpoint thống kê quản trị `GET /api/admin/stats/daily` (P5-05, spec §2.5)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from traffic_law_chatbot.api.admin_deps import require_admin
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.admin_stats import DayAggregate, TotalAggregate, fetch_admin_stats

router = APIRouter(prefix="/api/admin", tags=["admin"])

DEFAULT_DAYS = 30
MAX_DAYS = 90
# Spec §2.5 ghim lịch thống kê theo Asia/Ho_Chi_Minh (không theo APP_TIMEZONE như §2.3).
STATS_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")


class TokenStatsOut(BaseModel):
    prompt: int
    completion: int
    cached: int
    reasoning: int


class _AggregateOut(BaseModel):
    turns: int
    cost_usd: float
    guests: int
    accounts: int
    by_status: dict[str, int]
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    tokens: TokenStatsOut
    cost_unknown: int
    degraded: int
    feedback_up: int
    feedback_down: int


class DayStatsOut(_AggregateOut):
    day: str


class TotalStatsOut(_AggregateOut):
    pass


class StatsOut(BaseModel):
    days: list[DayStatsOut]
    totals: TotalStatsOut


def _aggregate_payload(aggregate: DayAggregate | TotalAggregate) -> dict[str, object]:
    return {
        "turns": aggregate.turns,
        "cost_usd": aggregate.cost_usd,
        "guests": aggregate.guests,
        "accounts": aggregate.accounts,
        "by_status": dict(aggregate.by_status),
        "latency_p50_ms": aggregate.latency_p50_ms,
        "latency_p95_ms": aggregate.latency_p95_ms,
        "tokens": asdict(aggregate.tokens),
        "cost_unknown": aggregate.cost_unknown,
        "degraded": aggregate.degraded,
        "feedback_up": aggregate.feedback_up,
        "feedback_down": aggregate.feedback_down,
    }


@router.get("/stats/daily", response_model=StatsOut)
async def get_daily_stats(
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
    days: Annotated[int, Query()] = DEFAULT_DAYS,
) -> StatsOut:
    state = request.app.state
    clamped_days = max(1, min(MAX_DAYS, days))
    timezone = STATS_TIMEZONE
    end_date = state.clock.now().astimezone(timezone).date()
    start_date = end_date - timedelta(days=clamped_days - 1)

    daily, totals = await fetch_admin_stats(
        state.db_pool,
        start_date=start_date,
        end_date=end_date,
        timezone_name=timezone.key,
    )
    return StatsOut(
        days=[DayStatsOut(day=aggregate.day.isoformat(), **_aggregate_payload(aggregate)) for aggregate in daily],
        totals=TotalStatsOut(**_aggregate_payload(totals)),
    )
