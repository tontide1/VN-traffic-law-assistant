"""Truy vấn đọc dữ liệu corpus và cài đặt SQL của port tìm kiếm văn bản."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.retrieval.ports import DEFAULT_SEARCH_LIMIT, LookupHit

_SNIPPET_CHARS = 240
_SNIPPET_LEAD = 80
_ADDRESS_SUFFIX = re.compile(r"(#tail|~[0-9]+)$")
_WHITESPACE = re.compile(r"\s+")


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


def split_address(address: str) -> tuple[str | None, str | None, str | None]:
    """Tách địa chỉ pháp lý (`Điều6.Khoản5.Điểmi`) thành Điều/Khoản/Điểm."""
    article = clause = point = None
    for segment in address.split("."):
        if segment.startswith("Điều"):
            article = segment
        elif segment.startswith("Khoản"):
            clause = segment
        elif segment.startswith("Điểm"):
            point = segment
    return article, clause, point


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _snippet(text: str, hit_at: int) -> str:
    start = max(0, hit_at - _SNIPPET_LEAD) if hit_at > 0 else 0
    return _WHITESPACE.sub(" ", text[start : start + _SNIPPET_CHARS]).strip()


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


class SqlDocumentSearch:
    """Cài đặt tạm của `DocumentSearch` bằng SQL; P2 thay bằng BM25 trong RAM."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def search(self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT) -> Sequence[LookupHit]:
        params: dict[str, Any] = {
            "q": query,
            "pattern": f"%{_escape_like(query)}%",
            "limit": limit,
        }
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    c.chunk_id,
                    c.doc_id,
                    d.number,
                    COALESCE(d.title, d.label) AS title,
                    regexp_replace(split_part(c.chunk_id, ':', 2), '(#tail|~[0-9]+)$', '') AS address,
                    c.status,
                    c.text,
                    similarity(c.text, %(q)s) AS score,
                    strpos(lower(c.text), lower(%(q)s)) AS hit_at
                FROM chunks c
                JOIN documents d ON d.doc_id = c.doc_id
                WHERE c.text ILIKE %(pattern)s
                ORDER BY score DESC, c.chunk_id
                LIMIT %(limit)s
                """,
                params,
            )
            rows = await cur.fetchall()

        hits: list[LookupHit] = []
        for row in rows:
            address = _ADDRESS_SUFFIX.sub("", row["address"] or "")
            article, clause, point = split_address(address)
            hits.append(
                LookupHit(
                    doc_id=row["doc_id"],
                    number=row["number"],
                    title=row["title"],
                    address=address,
                    article=article,
                    clause=clause,
                    point=point,
                    status=row["status"],
                    snippet=_snippet(row["text"], row["hit_at"]),
                    score=float(row["score"]),
                )
            )
        return hits
