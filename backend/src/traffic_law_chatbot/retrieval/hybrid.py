"""Truy hồi lai BM25 + dense và gộp hạng bằng RRF (ADR-0004, ADR-0006).

Hai nhánh chạy song song cho cùng danh sách truy vấn con (`1..3` câu). Nhánh dense nhúng
**một batch**, nhánh từ khoá gọi chỉ mục BM25F trong RAM; hai danh sách hạng được cộng dồn
một phép RRF (`k=60`) rồi cắt còn `candidates` (mặc định 20) ứng viên.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from contextlib import suppress

from traffic_law_chatbot.db.vector import VectorStore
from traffic_law_chatbot.pipeline.types import RetrievalOutcome
from traffic_law_chatbot.providers.ports import EmbeddingClient
from traffic_law_chatbot.retrieval.ports import DocumentSearch

DENSE_DEGRADED_REASON = "dense_khong_kha_dung"
DEFAULT_RRF_K = 60
DEFAULT_CANDIDATES = 20


def append_degraded_reason(reasons: Sequence[str], reason: str) -> tuple[str, ...]:
    """Thêm lý do suy giảm theo thứ tự xuất hiện, không ghi đè lý do trước."""
    if reason in reasons:
        return tuple(reasons)
    return (*reasons, reason)


def _fuse(
    bm25_lists: Sequence[Sequence[tuple[str, float]]], dense_hits: Sequence[tuple[int, str]], k: int
) -> list[str]:
    """Một phép tổng RRF cho mọi danh sách hạng; hoà điểm xếp theo `chunk_id` để tất định."""
    scores: dict[str, float] = defaultdict(float)
    for ranked in bm25_lists:
        for rank, (chunk_id, _score) in enumerate(ranked, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
    dense_by_query: dict[int, list[str]] = defaultdict(list)
    for query_index, chunk_id in dense_hits:
        dense_by_query[query_index].append(chunk_id)
    for ranked in dense_by_query.values():
        for rank, chunk_id in enumerate(ranked, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
    return sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))


async def _dense_search(
    vectors: Sequence[Sequence[float]],
    *,
    vector_store: VectorStore,
    limit: int,
) -> tuple[list[tuple[int, str]], str | None]:
    try:
        hits = await vector_store.search(vectors, limit=limit)
    except Exception:
        return [], DENSE_DEGRADED_REASON
    return [(hit.query_index, hit.chunk_id) for hit in hits], None


async def _bm25_search(
    queries: Sequence[str], *, document_search: DocumentSearch, limit: int
) -> list[Sequence[tuple[str, float]]]:
    return list(await asyncio.gather(*(document_search.rank_chunks(query, limit=limit) for query in queries)))


async def hybrid_retrieve(
    queries: Sequence[str],
    *,
    embedding_client: EmbeddingClient,
    document_search: DocumentSearch,
    vector_store: VectorStore,
    rrf_k: int = DEFAULT_RRF_K,
    candidates: int = DEFAULT_CANDIDATES,
    per_query_limit: int | None = None,
    degraded_reasons: Sequence[str] = (),
) -> RetrievalOutcome:
    """Nhúng 1 batch + BM25 song song, gộp RRF, trả tối đa `candidates` chunk_id.

    Lỗi nhúng/vector không làm hỏng lượt: kết quả chỉ còn nhánh BM25, `degraded=True` và
    `"dense_khong_kha_dung"` được **thêm** vào `degraded_reasons` đang có.
    """
    cleaned = [query for query in queries if query.strip()]
    if not cleaned:
        return RetrievalOutcome(degraded=bool(degraded_reasons), degraded_reasons=tuple(degraded_reasons))

    limit = per_query_limit if per_query_limit is not None else max(candidates, 1)
    bm25_task = asyncio.create_task(_bm25_search(cleaned, document_search=document_search, limit=limit))
    try:
        try:
            vectors = await embedding_client.embed(cleaned)
            if len(vectors) != len(cleaned):
                raise ValueError(f"số vector {len(vectors)} khác số truy vấn {len(cleaned)}")
        except Exception:
            dense_hits: list[tuple[int, str]] = []
            vector_error: str | None = DENSE_DEGRADED_REASON
        else:
            dense_task = asyncio.create_task(_dense_search(vectors, vector_store=vector_store, limit=limit))
            dense_hits, vector_error = await dense_task

        bm25_lists = await bm25_task
    finally:
        # Bị cắt khi đang chờ embedding: không để task BM25 mồ côi rồi chạy lại lần hai.
        if not bm25_task.done():
            bm25_task.cancel()
            with suppress(asyncio.CancelledError):
                await bm25_task
    reasons = tuple(degraded_reasons)
    if vector_error is not None:
        reasons = append_degraded_reason(reasons, vector_error)

    fused = _fuse(bm25_lists, dense_hits, rrf_k)
    return RetrievalOutcome(
        candidates=tuple(fused[:candidates]),
        degraded=bool(reasons),
        degraded_reasons=reasons,
    )
