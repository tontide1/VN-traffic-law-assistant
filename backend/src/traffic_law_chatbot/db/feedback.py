"""Đọc quyền ghi trace, upsert feedback và ghi báo lỗi trích dẫn (P4-06).

Bảng `feedback`/`citation_reports` đã có từ migration 0003 nên module này không tạo schema.
Chỉ vi phạm đúng ràng buộc `(trace_id, chunk_id, reason)` mới được map thành lỗi nghiệp vụ;
mọi lỗi DB khác phải nổi lên để endpoint không trả 409 sai nguyên nhân.
"""

from __future__ import annotations

from dataclasses import dataclass

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

CITATION_REPORT_UNIQUE_CONSTRAINT = "citation_reports_trace_id_chunk_id_reason_key"


@dataclass(frozen=True, slots=True)
class TraceAccess:
    """Chủ sở hữu một trace: account (nếu đăng nhập) hoặc hash IP của khách."""

    account_id: int | None
    client_ip_hash: str | None


class DuplicateCitationReport(Exception):
    """Đã có báo lỗi trích dẫn cùng `(trace_id, chunk_id, reason)`."""


async def load_trace_access(pool: AsyncConnectionPool, trace_id: int) -> TraceAccess | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT account_id, client_ip_hash FROM traces WHERE id = %s",
            (trace_id,),
        )
        row = await cur.fetchone()
    return TraceAccess(**row) if row else None


async def chunk_exists(pool: AsyncConnectionPool, chunk_id: str) -> bool:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT 1 FROM chunks WHERE chunk_id = %s", (chunk_id,))
        return await cur.fetchone() is not None


async def upsert_feedback(
    pool: AsyncConnectionPool,
    *,
    trace_id: int,
    account_id: int | None,
    rating: int,
    note: str | None,
) -> None:
    """Ghi đè feedback cũ của cùng trace (mỗi trace tối đa một dòng)."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO feedback (trace_id, account_id, rating, note)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (trace_id) DO UPDATE
            SET rating = EXCLUDED.rating, note = EXCLUDED.note, account_id = EXCLUDED.account_id
            """,
            (trace_id, account_id, rating, note),
        )


async def insert_citation_report(
    pool: AsyncConnectionPool,
    *,
    trace_id: int,
    chunk_id: str,
    reason: str,
    note: str | None,
) -> None:
    """Chèn báo lỗi trích dẫn; trùng bộ ba khoá ném `DuplicateCitationReport`."""
    try:
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO citation_reports (trace_id, chunk_id, reason, note)
                VALUES (%s, %s, %s, %s)
                """,
                (trace_id, chunk_id, reason, note),
            )
    except UniqueViolation as exc:
        if exc.diag.constraint_name != CITATION_REPORT_UNIQUE_CONSTRAINT:
            raise
        raise DuplicateCitationReport from exc
