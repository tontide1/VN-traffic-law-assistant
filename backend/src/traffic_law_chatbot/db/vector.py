"""Cổng `VectorStore` và cài đặt `pgvector` quét cosine chính xác (ADR-0004).

Một lượt truy hồi có `1..3` truy vấn con; tất cả vector được gửi trong **một** câu SQL
(`unnest(... ) WITH ORDINALITY` + `LATERAL`) để không nhân số round-trip theo pool 5 kết nối.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

_SEARCH_SQL = """
SELECT q.query_index, hit.chunk_id, hit.distance
FROM unnest(%s::vector[]) WITH ORDINALITY AS q(embedding, query_index)
JOIN LATERAL (
    SELECT c.chunk_id, c.embedding <=> q.embedding AS distance
    FROM chunks c
    WHERE NOT EXISTS (
        SELECT 1 FROM repeal_spans r WHERE r.chunk_id = c.chunk_id AND r.kind = 'stub'
    )
    ORDER BY c.embedding <=> q.embedding, c.chunk_id
    LIMIT %s
) AS hit ON true
ORDER BY q.query_index, hit.distance, hit.chunk_id
"""


@dataclass(frozen=True, slots=True)
class VectorHit:
    """Một kết quả vector kèm chỉ số truy vấn con đã sinh ra nó."""

    query_index: int
    chunk_id: str
    score: float


@runtime_checkable
class VectorStore(Protocol):
    async def search(self, vectors: Sequence[Sequence[float]], *, limit: int) -> Sequence[VectorHit]:
        """Trả kết quả gần nhất cho từng vector, cùng thứ tự `query_index` đầu vào."""
        ...


def vector_array_literal(vectors: Sequence[Sequence[float]]) -> str:
    """Mã hoá `vector[]` cho tham số `%s::vector[]` (psycopg không biết kiểu `vector`)."""
    rows = []
    for vector in vectors:
        values = ",".join(repr(float(value)) for value in vector)
        rows.append(f'"[{values}]"')
    return "{" + ",".join(rows) + "}"


class PgVectorStore:
    """Quét cosine chính xác trên `chunks`, loại chunk stub bãi bỏ (ADR-0007)."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def search(self, vectors: Sequence[Sequence[float]], *, limit: int) -> Sequence[VectorHit]:
        if not vectors or limit <= 0:
            return []
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_SEARCH_SQL, (vector_array_literal(vectors), limit))
            rows = await cur.fetchall()
        return [
            VectorHit(
                query_index=int(row["query_index"]) - 1,
                chunk_id=str(row["chunk_id"]),
                score=1.0 - float(row["distance"]),
            )
            for row in rows
        ]
