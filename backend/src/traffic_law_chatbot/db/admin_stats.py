"""Thống kê quản trị theo ngày từ `traces`/`feedback`/`citation_reports` (P5-05, spec §2.5).

Một truy vấn tổng hợp duy nhất (CTE vật hoá + `UNION ALL` nhánh tổng kỳ) gom theo ngày
lịch tại múi giờ được truyền vào (`Asia/Ho_Chi_Minh` theo spec §2.5); ngày không có lượt
được zero-fill trong Python để kết quả luôn đủ ngày liên tiếp. SQL chỉ đọc, tham số hoá.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

TRACE_STATUSES = ("answer", "answer_warning", "refusal", "xa_giao", "error", "budget")

_STATS_SQL = """
WITH trace_range AS MATERIALIZED (
    SELECT
        t.id,
        t.account_id,
        t.status,
        t.cost_usd,
        t.latency_ms,
        t.degraded,
        (t.created_at AT TIME ZONE %s)::date AS day,
        COALESCE((t.detail->'analyzer'->'usage'->>'prompt_tokens')::bigint, 0) + gen.prompt_tokens AS tok_prompt,
        COALESCE((t.detail->'analyzer'->'usage'->>'completion_tokens')::bigint, 0)
            + gen.completion_tokens AS tok_completion,
        COALESCE((t.detail->'analyzer'->'usage'->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)
            + gen.cached_tokens AS tok_cached,
        COALESCE((t.detail->'analyzer'->'usage'->'completion_tokens_details'->>'reasoning_tokens')::bigint, 0)
            + gen.reasoning_tokens AS tok_reasoning,
        ((t.detail->'chi_phi'->>'cost_unknown') = 'true') AS cost_unknown_flag
    FROM traces t
    LEFT JOIN LATERAL (
        SELECT
            COALESCE(SUM(COALESCE((elem->'usage'->>'prompt_tokens')::bigint, 0)), 0) AS prompt_tokens,
            COALESCE(SUM(COALESCE((elem->'usage'->>'completion_tokens')::bigint, 0)), 0) AS completion_tokens,
            COALESCE(SUM(COALESCE((elem->'usage'->'prompt_tokens_details'->>'cached_tokens')::bigint, 0)), 0)
                AS cached_tokens,
            COALESCE(
                SUM(COALESCE((elem->'usage'->'completion_tokens_details'->>'reasoning_tokens')::bigint, 0)),
                0
            ) AS reasoning_tokens
        FROM jsonb_array_elements(
            CASE
                WHEN jsonb_typeof(t.detail->'generations') = 'array' THEN t.detail->'generations'
                ELSE '[]'::jsonb
            END
        ) AS elem
    ) gen ON true
    WHERE (t.created_at AT TIME ZONE %s)::date BETWEEN %s AND %s
),
feedback_by_day AS (
    SELECT
        tr.day AS day,
        COUNT(*) FILTER (WHERE f.rating = 1) AS up,
        COUNT(*) FILTER (WHERE f.rating = -1) AS down
    FROM feedback f
    JOIN trace_range tr ON tr.id = f.trace_id
    GROUP BY tr.day
),
citation_by_day AS (
    SELECT tr.day AS day, COUNT(*) AS down
    FROM citation_reports c
    JOIN trace_range tr ON tr.id = c.trace_id
    GROUP BY tr.day
),
daily AS (
    SELECT
        tr.day AS day,
        COUNT(*) AS turns,
        COALESCE(SUM(tr.cost_usd), 0) AS cost_usd,
        COUNT(*) FILTER (WHERE tr.account_id IS NULL) AS guests,
        COUNT(DISTINCT tr.account_id) AS accounts,
        COUNT(*) FILTER (WHERE tr.status = 'answer') AS st_answer,
        COUNT(*) FILTER (WHERE tr.status = 'answer_warning') AS st_answer_warning,
        COUNT(*) FILTER (WHERE tr.status = 'refusal') AS st_refusal,
        COUNT(*) FILTER (WHERE tr.status = 'xa_giao') AS st_xa_giao,
        COUNT(*) FILTER (WHERE tr.status = 'error') AS st_error,
        COUNT(*) FILTER (WHERE tr.status = 'budget') AS st_budget,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY tr.latency_ms)
            FILTER (WHERE tr.status NOT IN ('error', 'budget')) AS latency_p50_ms,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY tr.latency_ms)
            FILTER (WHERE tr.status NOT IN ('error', 'budget')) AS latency_p95_ms,
        COALESCE(SUM(tr.tok_prompt), 0) AS tok_prompt,
        COALESCE(SUM(tr.tok_completion), 0) AS tok_completion,
        COALESCE(SUM(tr.tok_cached), 0) AS tok_cached,
        COALESCE(SUM(tr.tok_reasoning), 0) AS tok_reasoning,
        COUNT(*) FILTER (WHERE tr.cost_unknown_flag) AS cost_unknown,
        COUNT(*) FILTER (WHERE tr.degraded) AS degraded
    FROM trace_range tr
    GROUP BY tr.day
),
total_row AS (
    SELECT
        COUNT(*) AS turns,
        COALESCE(SUM(tr.cost_usd), 0) AS cost_usd,
        COUNT(*) FILTER (WHERE tr.account_id IS NULL) AS guests,
        COUNT(DISTINCT tr.account_id) AS accounts,
        COUNT(*) FILTER (WHERE tr.status = 'answer') AS st_answer,
        COUNT(*) FILTER (WHERE tr.status = 'answer_warning') AS st_answer_warning,
        COUNT(*) FILTER (WHERE tr.status = 'refusal') AS st_refusal,
        COUNT(*) FILTER (WHERE tr.status = 'xa_giao') AS st_xa_giao,
        COUNT(*) FILTER (WHERE tr.status = 'error') AS st_error,
        COUNT(*) FILTER (WHERE tr.status = 'budget') AS st_budget,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY tr.latency_ms)
            FILTER (WHERE tr.status NOT IN ('error', 'budget')) AS latency_p50_ms,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY tr.latency_ms)
            FILTER (WHERE tr.status NOT IN ('error', 'budget')) AS latency_p95_ms,
        COALESCE(SUM(tr.tok_prompt), 0) AS tok_prompt,
        COALESCE(SUM(tr.tok_completion), 0) AS tok_completion,
        COALESCE(SUM(tr.tok_cached), 0) AS tok_cached,
        COALESCE(SUM(tr.tok_reasoning), 0) AS tok_reasoning,
        COUNT(*) FILTER (WHERE tr.cost_unknown_flag) AS cost_unknown,
        COUNT(*) FILTER (WHERE tr.degraded) AS degraded
    FROM trace_range tr
)
SELECT * FROM (
SELECT
    'day' AS kind,
    d.day AS day,
    d.turns,
    d.cost_usd,
    d.guests,
    d.accounts,
    d.st_answer,
    d.st_answer_warning,
    d.st_refusal,
    d.st_xa_giao,
    d.st_error,
    d.st_budget,
    d.latency_p50_ms,
    d.latency_p95_ms,
    d.tok_prompt,
    d.tok_completion,
    d.tok_cached,
    d.tok_reasoning,
    d.cost_unknown,
    d.degraded,
    COALESCE(f.up, 0) AS feedback_up,
    COALESCE(f.down, 0) + COALESCE(c.down, 0) AS feedback_down
FROM daily d
LEFT JOIN feedback_by_day f ON f.day = d.day
LEFT JOIN citation_by_day c ON c.day = d.day
UNION ALL
SELECT
    'total' AS kind,
    NULL::date AS day,
    t.turns,
    t.cost_usd,
    t.guests,
    t.accounts,
    t.st_answer,
    t.st_answer_warning,
    t.st_refusal,
    t.st_xa_giao,
    t.st_error,
    t.st_budget,
    t.latency_p50_ms,
    t.latency_p95_ms,
    t.tok_prompt,
    t.tok_completion,
    t.tok_cached,
    t.tok_reasoning,
    t.cost_unknown,
    t.degraded,
    (
        SELECT COUNT(*) FROM feedback f JOIN trace_range tr ON tr.id = f.trace_id WHERE f.rating = 1
    ) AS feedback_up,
    (
        SELECT COUNT(*) FROM feedback f JOIN trace_range tr ON tr.id = f.trace_id WHERE f.rating = -1
    ) + (
        SELECT COUNT(*) FROM citation_reports c JOIN trace_range tr ON tr.id = c.trace_id
    ) AS feedback_down
FROM total_row t
) combined
ORDER BY CASE WHEN kind = 'total' THEN 1 ELSE 0 END, day ASC
"""


@dataclass(frozen=True, slots=True)
class TokenAggregate:
    prompt: int = 0
    completion: int = 0
    cached: int = 0
    reasoning: int = 0


@dataclass(frozen=True, slots=True)
class _AggregateFields:
    turns: int = 0
    cost_usd: float = 0.0
    guests: int = 0
    accounts: int = 0
    by_status: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TRACE_STATUSES, 0))
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    tokens: TokenAggregate = field(default_factory=TokenAggregate)
    cost_unknown: int = 0
    degraded: int = 0
    feedback_up: int = 0
    feedback_down: int = 0


@dataclass(frozen=True, slots=True)
class DayAggregate(_AggregateFields):
    day: date = date(2000, 1, 1)


@dataclass(frozen=True, slots=True)
class TotalAggregate(_AggregateFields):
    """Cùng phép tính với ngày nhưng trên cả kỳ; `accounts` là distinct toàn kỳ."""


def _as_int(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, Decimal):
        return int(value)
    return int(value)


def _as_float_or_none(value: Any) -> float | None:
    return None if value is None else float(value)


def _aggregate_from_row(row: dict[str, Any]) -> _AggregateFields:
    return _AggregateFields(
        turns=_as_int(row.get("turns")),
        cost_usd=float(row.get("cost_usd") or 0),
        guests=_as_int(row.get("guests")),
        accounts=_as_int(row.get("accounts")),
        by_status={
            "answer": _as_int(row.get("st_answer")),
            "answer_warning": _as_int(row.get("st_answer_warning")),
            "refusal": _as_int(row.get("st_refusal")),
            "xa_giao": _as_int(row.get("st_xa_giao")),
            "error": _as_int(row.get("st_error")),
            "budget": _as_int(row.get("st_budget")),
        },
        latency_p50_ms=_as_float_or_none(row.get("latency_p50_ms")),
        latency_p95_ms=_as_float_or_none(row.get("latency_p95_ms")),
        tokens=TokenAggregate(
            prompt=_as_int(row.get("tok_prompt")),
            completion=_as_int(row.get("tok_completion")),
            cached=_as_int(row.get("tok_cached")),
            reasoning=_as_int(row.get("tok_reasoning")),
        ),
        cost_unknown=_as_int(row.get("cost_unknown")),
        degraded=_as_int(row.get("degraded")),
        feedback_up=_as_int(row.get("feedback_up")),
        feedback_down=_as_int(row.get("feedback_down")),
    )


def _day_aggregate(day: date, agg: _AggregateFields) -> DayAggregate:
    return DayAggregate(
        day=day,
        turns=agg.turns,
        cost_usd=agg.cost_usd,
        guests=agg.guests,
        accounts=agg.accounts,
        by_status=agg.by_status,
        latency_p50_ms=agg.latency_p50_ms,
        latency_p95_ms=agg.latency_p95_ms,
        tokens=agg.tokens,
        cost_unknown=agg.cost_unknown,
        degraded=agg.degraded,
        feedback_up=agg.feedback_up,
        feedback_down=agg.feedback_down,
    )


async def fetch_admin_stats(
    pool: AsyncConnectionPool,
    *,
    start_date: date,
    end_date: date,
    timezone_name: str,
) -> tuple[list[DayAggregate], TotalAggregate]:
    """Đọc thống kê `[start_date, end_date]` theo múi giờ cho trước, zero-fill ngày trống."""
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_STATS_SQL, (timezone_name, timezone_name, start_date, end_date))
        rows = await cur.fetchall()

    by_day: dict[date, _AggregateFields] = {}
    total = TotalAggregate()
    for row in rows:
        agg = _aggregate_from_row(row)
        if row.get("kind") == "total":
            total = TotalAggregate(
                turns=agg.turns,
                cost_usd=agg.cost_usd,
                guests=agg.guests,
                accounts=agg.accounts,
                by_status=agg.by_status,
                latency_p50_ms=agg.latency_p50_ms,
                latency_p95_ms=agg.latency_p95_ms,
                tokens=agg.tokens,
                cost_unknown=agg.cost_unknown,
                degraded=agg.degraded,
                feedback_up=agg.feedback_up,
                feedback_down=agg.feedback_down,
            )
        elif row.get("day") is not None:
            by_day[row["day"]] = agg

    days: list[DayAggregate] = []
    current = start_date
    while current <= end_date:
        agg = by_day.get(current)
        days.append(_day_aggregate(current, agg) if agg is not None else _day_aggregate(current, _AggregateFields()))
        current += timedelta(days=1)
    return days, total
