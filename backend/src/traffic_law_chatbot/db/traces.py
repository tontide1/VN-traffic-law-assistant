"""Ghi `traces` hai pha cho mỗi lượt hỏi (ADR-0009, P3-08).

Pha 1 (`begin_trace`) chèn dòng ngay đầu lượt để có `trace_id` gửi kèm `done`; pha 2
(`finalize_trace`) cập nhật trạng thái, chi phí và `detail` JSONB sau khi lượt kết thúc —
kể cả khi client ngắt SSE. Cột `cost_usd` là `numeric(12,6)` nên chi phí được làm tròn và
kẹp không âm trước khi ghi.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import MAX_QUESTION_CHARS

_COST_QUANTUM = Decimal("0.000001")


def _cost_decimal(cost_usd: float) -> Decimal:
    """Chuẩn hoá về 6 chữ số thập phân và không âm (ràng buộc `CHECK` của `traces`)."""
    try:
        value = Decimal(str(cost_usd))
    except InvalidOperation:
        value = Decimal(0)
    if not value.is_finite():
        value = Decimal(0)
    if value < 0:
        value = Decimal(0)
    return value.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


class TraceRepository:
    """Chèn và cập nhật `traces`; không giữ transaction mở giữa hai pha."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def conversation_exists(self, conversation_id: int) -> bool:
        """Kiểm tra FK trước khi chèn để id rác không biến thành lỗi DB 503."""
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT 1 FROM conversations WHERE id = %s", (conversation_id,))
            return await cur.fetchone() is not None

    async def begin_trace(
        self,
        *,
        question: str,
        account_id: int | None = None,
        conversation_id: int | None = None,
        client_ip_hash: str | None = None,
    ) -> int:
        """Chèn dòng `traces` và trả `id`; cắt câu hỏi theo trần hợp đồng trước `INSERT`.

        `traces.question` có GIN `trgm` nên không được ghi nguyên văn câu hỏi dài.
        """
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO traces (account_id, conversation_id, client_ip_hash, question, status)
                VALUES (%s, %s, %s, %s, 'error')
                RETURNING id
                """,
                (
                    account_id,
                    conversation_id,
                    client_ip_hash,
                    question[:MAX_QUESTION_CHARS],
                ),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được trace_id")
        return int(row[0])

    async def finalize_trace(
        self,
        trace_id: int,
        *,
        status: str,
        intent: str | None = None,
        degraded: bool = False,
        cost_usd: float = 0.0,
        latency_ms: int = 0,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Cập nhật trạng thái cuối; hàm này phải chạy trong task nền shielded."""
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE traces
                SET status = %s,
                    intent = %s,
                    degraded = %s,
                    cost_usd = %s,
                    latency_ms = %s,
                    detail = %s
                WHERE id = %s
                """,
                (
                    status,
                    intent,
                    degraded,
                    _cost_decimal(cost_usd),
                    max(0, int(latency_ms)),
                    Jsonb(detail or {}),
                    trace_id,
                ),
            )
