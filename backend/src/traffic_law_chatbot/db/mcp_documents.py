"""Truy vấn phân trang `provisions` cho công cụ MCP `get_document`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True, slots=True)
class McpDocumentHeader:
    doc_id: str
    number: str
    title: str
    status: str
    status_note: str
    loaded: bool
    effective: date | None


@dataclass(frozen=True, slots=True)
class McpProvision:
    order: int
    id: str | None
    kind: str
    address: str | None
    text: str
    status: str


@dataclass(frozen=True, slots=True)
class FutureEffectivityNote:
    provision_id: str
    effective_from: date
    source_doc: str
    note: str


@dataclass(frozen=True, slots=True)
class ProvisionFootnote:
    provision_id: str
    anchor: str | None
    text: str


class McpDocumentRepository:
    """Header văn bản + điều khoản phân trang tại SQL.

    Bộ lọc Điều khớp đúng ID Điều (`doc_id:ĐiềuN`) hoặc hậu duệ có dấu phân cách `.`
    (`starts_with`), nên `Điều 6` không bao giờ lẫn `Điều 60`.
    """

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get_header(self, doc_id: str) -> McpDocumentHeader | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT doc_id, number, COALESCE(title, label) AS title, status, status_note, loaded, effective
                FROM documents
                WHERE doc_id = %s
                """,
                (doc_id,),
            )
            row = await cur.fetchone()
        return McpDocumentHeader(**row) if row else None

    async def count_provisions(self, *, doc_id: str, article_id: str | None) -> int:
        condition, extra = _article_filter(article_id)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                f"SELECT count(*) FROM provisions WHERE {condition}",
                (doc_id, *extra),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def count_provisions_before(self, *, doc_id: str, article_id: str | None, order: int) -> int:
        condition, extra = _article_filter(article_id)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                f'SELECT count(*) FROM provisions WHERE {condition} AND "order" < %s',
                (doc_id, *extra, order),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def list_provisions_page(
        self,
        *,
        doc_id: str,
        article_id: str | None,
        offset: int,
        limit: int,
    ) -> list[McpProvision]:
        condition, extra = _article_filter(article_id)
        return await self._list(
            f"""
            SELECT "order", id, kind, address, text, status
            FROM provisions
            WHERE {condition}
            ORDER BY "order" ASC
            LIMIT %s OFFSET %s
            """,
            (doc_id, *extra, limit, offset),
        )

    async def list_provisions_from_order(
        self,
        *,
        doc_id: str,
        article_id: str | None,
        min_order: int,
        limit: int,
    ) -> list[McpProvision]:
        condition, extra = _article_filter(article_id)
        return await self._list(
            f"""
            SELECT "order", id, kind, address, text, status
            FROM provisions
            WHERE {condition} AND "order" >= %s
            ORDER BY "order" ASC
            LIMIT %s
            """,
            (doc_id, *extra, min_order, limit),
        )

    async def future_effectivity(self, provision_ids: Sequence[str]) -> list[FutureEffectivityNote]:
        if not provision_ids:
            return []
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT provision_id, effective_from, source_doc, note
                FROM future_effectivity
                WHERE provision_id = ANY(%s)
                ORDER BY provision_id, effective_from, id
                """,
                (list(provision_ids),),
            )
            rows = await cur.fetchall()
        return [FutureEffectivityNote(**row) for row in rows]

    async def footnotes(self, provision_ids: Sequence[str]) -> list[ProvisionFootnote]:
        if not provision_ids:
            return []
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT parent AS provision_id, address AS anchor, text
                FROM provisions
                WHERE parent = ANY(%s) AND kind = 'footnote'
                ORDER BY parent, "order" ASC
                """,
                (list(provision_ids),),
            )
            rows = await cur.fetchall()
        return [ProvisionFootnote(**row) for row in rows]

    async def _list(self, sql: str, params: tuple[object, ...]) -> list[McpProvision]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            rows = await cur.fetchall()
        return [McpProvision(**row) for row in rows]


def _article_filter(article_id: str | None) -> tuple[str, tuple[object, ...]]:
    if article_id is None:
        return "doc_id = %s", ()
    return "doc_id = %s AND (id = %s OR starts_with(id, %s))", (article_id, f"{article_id}.")
