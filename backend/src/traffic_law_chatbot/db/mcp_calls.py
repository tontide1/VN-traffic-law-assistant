"""Nhật ký Lượt gọi công cụ MCP và đếm hạn mức theo principal (ADR-0011)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.quota import local_day_bounds

MCP_IP_QUOTA_WINDOW = timedelta(hours=1)
FINAL_MCP_CALL_STATUSES = frozenset({"ok", "error", "cancelled"})
_COST_QUANTUM = Decimal("0.000001")


def _cost_decimal(cost_usd: float) -> Decimal:
    try:
        value = Decimal(str(cost_usd))
    except InvalidOperation:
        value = Decimal(0)
    if not value.is_finite() or value < 0:
        value = Decimal(0)
    return value.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


class McpCallRepository:
    """Pha 1 chèn `running` trước khi chạy tool; pha 2 chốt trạng thái/chi phí sau khi xong."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def count_ip_calls(self, *, ip_hash: str, now: datetime) -> int:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT count(*) FROM mcp_calls
                WHERE principal_kind IN ('ip', 'static_token')
                  AND client_ip_hash = %s
                  AND created_at > %s
                """,
                (ip_hash, now - MCP_IP_QUOTA_WINDOW),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def count_account_calls(self, *, account_id: int, now: datetime, tz: ZoneInfo) -> int:
        start, end = local_day_bounds(now, tz)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT count(*) FROM mcp_calls
                WHERE principal_kind = 'account'
                  AND account_id = %s
                  AND created_at >= %s
                  AND created_at < %s
                """,
                (account_id, start, end),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def begin_call(
        self,
        *,
        principal_kind: str,
        account_id: int | None,
        client_ip_hash: str | None,
        tool_name: str,
        created_at: datetime,
    ) -> int:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO mcp_calls (created_at, principal_kind, account_id, client_ip_hash, tool_name, status)
                VALUES (%s, %s, %s, %s, %s, 'running')
                RETURNING id
                """,
                (created_at, principal_kind, account_id, client_ip_hash, tool_name),
            )
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    async def finalize_call(
        self,
        call_id: int,
        *,
        status: str,
        error_code: str | None = None,
        rerank_used: bool = False,
        degraded: bool = False,
        cost_usd: float = 0.0,
        latency_ms: int = 0,
    ) -> None:
        if status not in FINAL_MCP_CALL_STATUSES:
            raise ValueError(f"trạng thái chốt MCP không hợp lệ: {status!r}")
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE mcp_calls
                SET status = %s,
                    error_code = %s,
                    rerank_used = %s,
                    degraded = %s,
                    cost_usd = %s,
                    latency_ms = %s
                WHERE id = %s AND status = 'running'
                """,
                (
                    status,
                    error_code,
                    rerank_used,
                    degraded,
                    _cost_decimal(cost_usd),
                    max(0, int(latency_ms)),
                    call_id,
                ),
            )

    async def cleanup_orphans(self, *, now: datetime, older_than_seconds: int, batch_size: int = 100) -> int:
        """Chốt `running` quá hạn thành lỗi `orphan_timeout`; không đụng dòng vừa tạo."""
        cutoff = now - timedelta(seconds=older_than_seconds)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                WITH stale AS (
                    SELECT id FROM mcp_calls
                    WHERE status = 'running' AND created_at < %s
                    ORDER BY id
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE mcp_calls AS c
                SET status = 'error',
                    error_code = 'orphan_timeout',
                    latency_ms = GREATEST(
                        0,
                        ROUND(EXTRACT(EPOCH FROM (%s - c.created_at)) * 1000)::integer
                    )
                FROM stale
                WHERE c.id = stale.id
                RETURNING c.id
                """,
                (cutoff, batch_size, now),
            )
            rows = await cur.fetchall()
        return len(rows)
