"""Cài đặt `DocumentSearch` bằng BM25F trong RAM, dựng lúc khởi động từ PostgreSQL (P2-05)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import Bm25Config
from traffic_law_chatbot.corpus.integrity import (
    CorpusIntegrityError,
    CorpusVersionMismatchError,
    dataset_version_of,
    manifest_file_sha256,
)
from traffic_law_chatbot.retrieval.address import (
    chunk_address,
    display_segment,
    format_dia_chi,
    split_address,
)
from traffic_law_chatbot.retrieval.bm25 import Bm25Engine, Bm25Params
from traffic_law_chatbot.retrieval.expansion import ExpansionRule, expand_query, load_expansion_rules
from traffic_law_chatbot.retrieval.ports import DEFAULT_SEARCH_LIMIT, LookupHit
from traffic_law_chatbot.retrieval.text import tokenize_fields

QUERY_NORMALIZATION_FILE = Path("provenance") / "query_normalization.toml"
_SNIPPET_CHARS = 240
_SNIPPET_LEAD = 80
_WHITESPACE = re.compile(r"\s+")

# Chunk stub bãi bỏ rỗng thân không vào truy hồi thường (ADR-0007).
_LOAD_CHUNKS_SQL = """
SELECT c.chunk_id,
       c.doc_id,
       d.number,
       COALESCE(d.title, d.label) AS title,
       c.status,
       c.header,
       c.body,
       c.text
FROM chunks c
JOIN documents d ON d.doc_id = c.doc_id
WHERE NOT EXISTS (
    SELECT 1 FROM repeal_spans r WHERE r.chunk_id = c.chunk_id AND r.kind = 'stub'
)
ORDER BY c.chunk_id
"""


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    chunk_id: str
    doc_id: str
    number: str | None
    title: str | None
    status: str | None
    header: str
    body: str
    text: str


def _snippet(text: str, hit_at: int) -> str:
    start = max(0, hit_at - _SNIPPET_LEAD) if hit_at > 0 else 0
    return _WHITESPACE.sub(" ", text[start : start + _SNIPPET_CHARS]).strip()


def _hit_offset(text: str, terms: Sequence[str]) -> int:
    lowered = text.lower()
    offsets = [offset for offset in (lowered.find(term) for term in terms) if offset >= 0]
    return min(offsets) if offsets else 0


class Bm25DocumentSearch:
    """Tìm kiếm từ khoá trong RAM; tra `chunk_id` → `LookupHit` qua metadata đã nạp sẵn."""

    def __init__(
        self,
        engine: Bm25Engine,
        chunks: dict[str, ChunkRecord],
        rules: tuple[ExpansionRule, ...],
    ) -> None:
        self._engine = engine
        self._chunks = chunks
        self._rules = rules

    @classmethod
    def from_rows(
        cls,
        rows: Sequence[dict],
        *,
        params: Bm25Params,
        rules: tuple[ExpansionRule, ...],
    ) -> Bm25DocumentSearch:
        engine = Bm25Engine(params)
        chunks: dict[str, ChunkRecord] = {}
        for row in rows:
            record = ChunkRecord(**row)
            chunks[record.chunk_id] = record
            engine.add(record.chunk_id, tokenize_fields(record.header, record.body))
        engine.finalize()
        return cls(engine, chunks, rules)

    @property
    def indexed_chunks(self) -> int:
        return self._engine.size

    async def search(self, query: str, *, limit: int = DEFAULT_SEARCH_LIMIT) -> Sequence[LookupHit]:
        expanded = expand_query(query, self._rules)
        if not expanded.original:
            return []
        ranked = self._engine.search(expanded.original, expanded.phrases, limit=limit)
        query_terms = [token for phrase, _ in expanded.phrases for token in phrase]
        hits: list[LookupHit] = []
        for chunk_id, score in ranked:
            chunk = self._chunks[chunk_id]
            address = chunk_address(chunk_id)
            article, clause, point = split_address(address)
            hits.append(
                LookupHit(
                    doc_id=chunk.doc_id,
                    number=chunk.number,
                    title=chunk.title,
                    address=format_dia_chi(chunk.number, address),
                    article=display_segment(article),
                    clause=display_segment(clause),
                    point=display_segment(point),
                    status=chunk.status,
                    snippet=_snippet(chunk.text, _hit_offset(chunk.text, query_terms)),
                    score=float(score),
                )
            )
        return hits

    async def rank_chunks(self, query: str, *, limit: int) -> Sequence[tuple[str, float]]:
        """`(chunk_id, score)` đã xếp hạng từ chỉ mục BM25F trong RAM, không round-trip DB."""
        expanded = expand_query(query, self._rules)
        if not expanded.original:
            return []
        return self._engine.search(expanded.original, expanded.phrases, limit=limit)


async def verify_corpus_meta(pool: AsyncConnectionPool, corpus_dir: Path) -> None:
    """Fail-closed khi `corpus_meta` thiếu hoặc khác bộ dữ liệu trên đĩa."""
    if not (Path(corpus_dir) / "MANIFEST.sha256").is_file():
        raise CorpusIntegrityError(f"không tìm thấy corpus tại {corpus_dir}")
    expected = (dataset_version_of(corpus_dir), manifest_file_sha256(Path(corpus_dir) / "MANIFEST.sha256"))
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT dataset_version, manifest_sha256 FROM corpus_meta")
        row = await cur.fetchone()
    if row is None:
        raise CorpusVersionMismatchError(
            "corpus_meta rỗng: database chưa nạp corpus khớp bản trên đĩa "
            f"{expected[0]}/{expected[1]}"
        )
    if (row["dataset_version"], row["manifest_sha256"]) != expected:
        raise CorpusVersionMismatchError(
            "corpus_meta không khớp corpus trên đĩa: "
            f"database={row['dataset_version']}/{row['manifest_sha256']} "
            f"đĩa={expected[0]}/{expected[1]}"
        )


async def build_bm25_search(pool: AsyncConnectionPool, *, corpus_dir: Path, config: Bm25Config) -> Bm25DocumentSearch:
    """Dựng chỉ mục từ `chunks` trong PostgreSQL; token hoá và chấm điểm chạy trong threadpool."""
    await verify_corpus_meta(pool, corpus_dir)
    rules = load_expansion_rules(
        Path(corpus_dir) / QUERY_NORMALIZATION_FILE,
        ambiguous_weight=config.ambiguous_expansion_weight,
    )
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LOAD_CHUNKS_SQL)
        rows = await cur.fetchall()
    params = Bm25Params.from_config(config)
    return await asyncio.to_thread(Bm25DocumentSearch.from_rows, rows, params=params, rules=rules)
