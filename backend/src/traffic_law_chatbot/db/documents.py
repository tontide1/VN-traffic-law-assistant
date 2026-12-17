"""Truy vấn đọc dữ liệu corpus cho endpoint công khai `/api/documents*`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

DOCUMENT_STATUSES = frozenset({"in-force", "in-force-amended", "repealed", "superseded"})


@dataclass(frozen=True, slots=True)
class CatalogDocument:
    doc_id: str
    number: str
    title: str
    status: str
    loaded: bool
    status_note: str


@dataclass(frozen=True, slots=True)
class DocumentSummary:
    doc_id: str
    number: str
    title: str
    status: str


@dataclass(frozen=True, slots=True)
class DocumentHeader:
    doc_id: str
    number: str
    title: str
    status: str | None
    effective: date | None
    status_note: str | None


@dataclass(frozen=True, slots=True)
class ProvisionRow:
    id: str | None
    address: str | None
    kind: str
    text: str
    status: str | None


class DocumentRepository:
    """Đọc `documents`/`provisions`; chỉ dùng cho endpoint công khai P1."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def list_documents(self) -> list[DocumentSummary]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT doc_id, number, COALESCE(title, label) AS title, status
                FROM documents
                ORDER BY doc_id
                """
            )
            rows = await cur.fetchall()
        return [DocumentSummary(**row) for row in rows]

    async def list_catalog_documents(self, *, status: str | None = None) -> list[CatalogDocument]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT doc_id, number, COALESCE(title, label) AS title, status, loaded, status_note
                FROM documents
                WHERE (%s::text IS NULL OR status = %s)
                ORDER BY doc_id
                """,
                (status, status),
            )
            rows = await cur.fetchall()
        return [CatalogDocument(**row) for row in rows]

    async def get_document(self, doc_id: str) -> DocumentHeader | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT doc_id, number, COALESCE(title, label) AS title, status, effective, status_note
                FROM documents
                WHERE doc_id = %s
                """,
                (doc_id,),
            )
            row = await cur.fetchone()
        return DocumentHeader(**row) if row else None

    async def list_provisions(self, doc_id: str) -> list[ProvisionRow]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, address, kind, text, status
                FROM provisions
                WHERE doc_id = %s
                ORDER BY "order"
                """,
                (doc_id,),
            )
            rows = await cur.fetchall()
        return [ProvisionRow(**row) for row in rows]
