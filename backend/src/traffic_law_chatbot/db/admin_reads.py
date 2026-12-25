"""Đọc vận hành cho Admin SPA: traces, feedback hợp nhất và usage 30 ngày (P5-03, spec §2.3).

Mọi truy vấn đều tham số hoá và liệt kê cột tường minh; không trả cột nhạy cảm như
`client_ip_hash` hay `password_hash`. Chi phí `numeric` được đổi sang `float` ngay ở
tầng này để JSON luôn là số.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

TRACE_STATUSES = frozenset({"answer", "answer_warning", "refusal", "xa_giao", "error", "budget"})

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
USAGE_DAYS = 30


@dataclass(frozen=True, slots=True)
class AdminTrace:
    id: int
    created_at: datetime
    account_id: int | None
    status: str
    intent: str | None
    degraded: bool
    cost_usd: float
    latency_ms: int
    cau_hoi: str | None


@dataclass(frozen=True, slots=True)
class AdminTraceDetail:
    id: int
    created_at: datetime
    status: str
    cost_usd: float
    latency_ms: int
    detail: Any


@dataclass(frozen=True, slots=True)
class AdminFeedback:
    id: int
    trace_id: int
    kind: str
    rating: int | None
    note: str | None
    chunk_id: str | None
    reason: str | None
    address: str | None
    created_at: datetime
    status: str
    intent: str | None
    cau_hoi: str | None


@dataclass(frozen=True, slots=True)
class AdminUsage:
    account_id: int
    email: str
    turns: int
    cost_usd: float
    last_active_at: datetime | None
    last_status: str | None


def _clamp_limit(limit: int) -> int:
    return min(max(int(limit), 1), MAX_LIMIT)


def _clamp_offset(offset: int) -> int:
    return max(int(offset), 0)


def usage_cutoff(now: datetime, tz: ZoneInfo) -> datetime:
    """Đầu ngày lịch (theo `tz`) của ngày cách hôm nay `USAGE_DAYS - 1` ngày, quy về UTC."""
    today = now.astimezone(tz).date()
    start_local = datetime.combine(today - timedelta(days=USAGE_DAYS - 1), time.min, tzinfo=tz)
    return start_local.astimezone(UTC)


class AdminReadsRepository:
    """Truy vấn đọc cho các tab vận hành của Admin SPA; chỉ đọc, không ghi."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def list_traces(
        self,
        *,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
        status: str | None = None,
    ) -> list[AdminTrace]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, created_at, account_id, status, intent, degraded,
                       cost_usd, latency_ms, question AS cau_hoi
                FROM traces
                WHERE (%s::text IS NULL OR status = %s)
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (status, status, _clamp_limit(limit), _clamp_offset(offset)),
            )
            rows = await cur.fetchall()
        return [
            AdminTrace(
                id=int(row["id"]),
                created_at=row["created_at"],
                account_id=row["account_id"],
                status=row["status"],
                intent=row["intent"],
                degraded=bool(row["degraded"]),
                cost_usd=float(row["cost_usd"]),
                latency_ms=int(row["latency_ms"]),
                cau_hoi=row["cau_hoi"],
            )
            for row in rows
        ]

    async def get_trace(self, trace_id: int) -> AdminTraceDetail | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, created_at, status, cost_usd, latency_ms, detail
                FROM traces
                WHERE id = %s
                """,
                (trace_id,),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        return AdminTraceDetail(
            id=int(row["id"]),
            created_at=row["created_at"],
            status=row["status"],
            cost_usd=float(row["cost_usd"]),
            latency_ms=int(row["latency_ms"]),
            detail=row["detail"],
        )

    async def list_feedback(
        self, *, limit: int = DEFAULT_LIMIT, offset: int = 0, open_only: bool = False,
        kind: str | None = None, feedback_id: int | None = None,
    ) -> list[AdminFeedback]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, trace_id, kind, rating, note, chunk_id, reason, address,
                       created_at, status, intent, cau_hoi
                FROM (
                    SELECT f.id AS id,
                           f.trace_id AS trace_id,
                           'rating'::text AS kind,
                           f.rating::smallint AS rating,
                           f.note AS note,
                           NULL::text AS chunk_id,
                           NULL::text AS reason,
                           NULL::text AS address,
                           f.created_at AS created_at,
                           t.status AS status,
                           t.intent AS intent,
                           t.question AS cau_hoi
                    FROM feedback AS f
                    JOIN traces AS t ON t.id = f.trace_id
                    UNION ALL
                    SELECT c.id,
                           c.trace_id,
                           'citation'::text,
                           NULL::smallint,
                           c.note,
                           c.chunk_id,
                           c.reason,
                           NULL::text,
                           c.created_at,
                           t.status,
                           t.intent,
                           t.question
                    FROM citation_reports AS c
                    JOIN traces AS t ON t.id = c.trace_id
                ) AS combined
                WHERE (%s::text IS NULL OR kind = %s)
                  AND (%s::bigint IS NULL OR id = %s)
                  AND (NOT %s OR NOT EXISTS (
                    SELECT 1 FROM copilot_feedback_resolutions AS r
                    WHERE r.feedback_kind = combined.kind AND r.feedback_id = combined.id
                  ))
                ORDER BY created_at DESC, id DESC, kind DESC
                LIMIT %s OFFSET %s
                """,
                (kind, kind, feedback_id, feedback_id, open_only, _clamp_limit(limit), _clamp_offset(offset)),
            )
            rows = await cur.fetchall()
        return [
            AdminFeedback(
                id=int(row["id"]),
                trace_id=int(row["trace_id"]),
                kind=row["kind"],
                rating=row["rating"],
                note=row["note"],
                chunk_id=row["chunk_id"],
                reason=row["reason"],
                address=row["address"],
                created_at=row["created_at"],
                status=row["status"],
                intent=row["intent"],
                cau_hoi=row["cau_hoi"],
            )
            for row in rows
        ]

    async def list_usage(self, *, now: datetime, tz: ZoneInfo) -> list[AdminUsage]:
        """Mọi tài khoản (kể cả 0 lượt) với tổng hợp trong cửa sổ `USAGE_DAYS` ngày gần nhất."""
        cutoff = usage_cutoff(now, tz)
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT a.id AS account_id,
                       a.email AS email,
                       COUNT(t.id) AS turns,
                       COALESCE(SUM(t.cost_usd), 0) AS cost_usd,
                       MAX(t.created_at) AS last_active_at,
                       (
                           SELECT latest.status
                           FROM traces AS latest
                           WHERE latest.account_id = a.id
                             AND latest.created_at >= %s
                             AND latest.created_at <= %s
                           ORDER BY latest.created_at DESC, latest.id DESC
                           LIMIT 1
                       ) AS last_status
                FROM accounts AS a
                LEFT JOIN traces AS t
                  ON t.account_id = a.id
                 AND t.created_at >= %s
                 AND t.created_at <= %s
                GROUP BY a.id, a.email
                ORDER BY a.id
                """,
                (cutoff, now, cutoff, now),
            )
            rows = await cur.fetchall()
        return [
            AdminUsage(
                account_id=int(row["account_id"]),
                email=row["email"],
                turns=int(row["turns"]),
                cost_usd=float(row["cost_usd"]),
                last_active_at=row["last_active_at"],
                last_status=row["last_status"],
            )
            for row in rows
        ]
