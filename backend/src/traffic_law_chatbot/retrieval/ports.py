"""Port truy hồi văn bản.

P1 cài đặt mặc định bằng SQL trên `chunks`/`documents`; P2 thay bằng BM25 trong RAM qua
cùng hợp đồng nên router không đổi.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

DEFAULT_SEARCH_LIMIT = 20


@dataclass(frozen=True, slots=True)
class LookupHit:
    doc_id: str
    number: str | None
    title: str | None
    address: str
    article: str | None
    clause: str | None
    point: str | None
    status: str | None
    snippet: str
    score: float


@runtime_checkable
class DocumentSearch(Protocol):
    async def search(self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT) -> Sequence[LookupHit]:
        """Trả tối đa `limit` kết quả cho `query` (gọi chỉ khi query đã đủ dài)."""
        ...

    async def rank_chunks(self, query: str, *, limit: int) -> Sequence[tuple[str, float]]:
        """Trả `(chunk_id, score)` đã xếp hạng từ chỉ mục BM25F trong RAM (không round-trip DB)."""
        ...
