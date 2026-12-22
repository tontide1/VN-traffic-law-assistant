"""Tìm kiếm pháp lý không phí cho MCP: hybrid + Bước cấu trúc + làm giàu bằng chứng.

Không gọi model (không Jev rerank/DeepSeek), không tạo `traces`; chính sách stub của search
tắt `allow_pinned_stubs` và kiểm lại sau khi kéo liên kết sửa đổi. Khi `limit` cắt mất sửa
đổi bắt buộc, trả cờ `incomplete_amendments` kèm địa chỉ cần đọc tiếp thay vì bỏ im lặng.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig
from traffic_law_chatbot.db.vector import VectorStore
from traffic_law_chatbot.pipeline.legal_address import AliasMap, extract_legal_addresses
from traffic_law_chatbot.pipeline.types import EvidenceChunk
from traffic_law_chatbot.providers.ports import EmbeddingClient
from traffic_law_chatbot.retrieval.address import chunk_address, format_dia_chi
from traffic_law_chatbot.retrieval.hybrid import hybrid_retrieve
from traffic_law_chatbot.retrieval.ports import DocumentSearch
from traffic_law_chatbot.retrieval.structure import TIMEZONE, LegalStructureStep
from traffic_law_chatbot.security.clock import Clock

_FACETS_SQL = """
SELECT c.chunk_id, c.header, d.status AS doc_status, d.status_note
FROM chunks c
JOIN documents d ON d.doc_id = c.doc_id
WHERE c.chunk_id = ANY(%s)
"""

_REPEAL_SQL = """
SELECT chunk_id, provision_id, span, kind
FROM repeal_spans
WHERE chunk_id = ANY(%s) AND kind IN ('phrase', 'provision')
ORDER BY chunk_id, id
"""

_FUTURE_SQL = """
SELECT chunk_id, provision_id, source_doc, effective_from, source_quote, applies_to, note
FROM future_effectivity
WHERE chunk_id = ANY(%s)
ORDER BY chunk_id, effective_from, id
"""

_REQUIRED_AMENDMENTS_SQL = """
SELECT DISTINCT l.chunk_id AS amended_chunk_id, l.resolved_chunk_id, d.number
FROM amendment_links l
JOIN chunks c ON c.chunk_id = l.resolved_chunk_id
JOIN documents d ON d.doc_id = c.doc_id
WHERE l.chunk_id = ANY(%s)
  AND l.link_kind = 'active'
  AND l.resolved_chunk_id IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM repeal_spans r WHERE r.chunk_id = l.resolved_chunk_id AND r.kind = 'stub'
  )
ORDER BY l.chunk_id, l.resolved_chunk_id
"""


@dataclass(frozen=True, slots=True)
class SearchEvidence:
    n: int
    chunk_id: str
    loi_dan: str
    noi_dung: str
    doc_id: str
    so_hieu: str | None
    dia_chi: str
    loai_van_ban: str | None
    nhan: str | None
    dieu: str | None
    khoan: str | None
    diem: str | None
    trang_thai: str
    hieu_luc: str
    ngay_hieu_luc: str | None
    ngay_ap_dung: tuple[str, ...]
    hieu_luc_tung_phan: dict[str, object]
    hieu_luc_tuong_lai: tuple[dict[str, object], ...]
    ghi_chu: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "chunk_id": self.chunk_id,
            "loi_dan": self.loi_dan,
            "noi_dung": self.noi_dung,
            "doc_id": self.doc_id,
            "so_hieu": self.so_hieu,
            "dia_chi": self.dia_chi,
            "loai_van_ban": self.loai_van_ban,
            "nhan": self.nhan,
            "dieu": self.dieu,
            "khoan": self.khoan,
            "diem": self.diem,
            "trang_thai": self.trang_thai,
            "hieu_luc": self.hieu_luc,
            "ngay_hieu_luc": self.ngay_hieu_luc,
            "ngay_ap_dung": list(self.ngay_ap_dung),
            "hieu_luc_tung_phan": {
                "co_phan_bi_bai_bo": self.hieu_luc_tung_phan["co_phan_bi_bai_bo"],
                "phan_bi_bai_bo": list(self.hieu_luc_tung_phan["phan_bi_bai_bo"]),
            },
            "hieu_luc_tuong_lai": [dict(entry) for entry in self.hieu_luc_tuong_lai],
            "ghi_chu": list(self.ghi_chu),
        }


@dataclass(frozen=True, slots=True)
class SearchRerankOutcome:
    candidates: tuple[str, ...]
    degraded_reasons: tuple[str, ...] = ()
    rerank_used: bool = False
    cost_usd: float = 0.0


class SearchReranker(Protocol):
    async def rerank(
        self,
        question: str,
        candidates: Sequence[str],
        *,
        initial_degraded_reasons: Sequence[str] = (),
    ) -> SearchRerankOutcome: ...


@dataclass(frozen=True, slots=True)
class LegalSearchOutcome:
    evidence: tuple[SearchEvidence, ...]
    incomplete_amendments: bool = False
    missing_amendment_addresses: tuple[str, ...] = ()
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    rerank_used: bool = False
    cost_usd: float = 0.0


class LegalSearchService:
    """Chạy truy vấn `search_traffic_law` trên kho đã nạp, không phụ thuộc MCP/HTTP."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        clock: Clock,
        embedding_client: EmbeddingClient,
        document_search: DocumentSearch,
        vector_store: VectorStore,
        alias_map: AliasMap,
        pipeline: PipelineConfig,
        reranker: SearchReranker | None = None,
    ) -> None:
        self._pool = pool
        self._clock = clock
        self._embedding_client = embedding_client
        self._document_search = document_search
        self._vector_store = vector_store
        self._alias_map = alias_map
        self._pipeline = pipeline
        self._reranker = reranker

    async def search(self, query: str, *, limit: int) -> LegalSearchOutcome:
        today = self._today()
        addresses = extract_legal_addresses(query, self._alias_map)
        retrieval = await hybrid_retrieve(
            (query,),
            embedding_client=self._embedding_client,
            document_search=self._document_search,
            vector_store=self._vector_store,
            rrf_k=self._pipeline.retrieval.rrf_k,
            candidates=self._pipeline.retrieval.candidates,
        )
        reasons = list(retrieval.degraded_reasons)
        ordered = retrieval.candidates
        rerank_used = False
        cost_usd = 0.0
        if self._reranker is not None:
            reranked = await self._reranker.rerank(
                query,
                retrieval.candidates,
                initial_degraded_reasons=retrieval.degraded_reasons,
            )
            ordered = reranked.candidates
            for reason in reranked.degraded_reasons:
                if reason not in reasons:
                    reasons.append(reason)
            rerank_used = reranked.rerank_used
            cost_usd = reranked.cost_usd
        # Trần ứng viên vào Bước cấu trúc bằng với trần chat để luật cắt/đẩy chunk sửa đổi
        # hoạt động nhất quán; thứ tự đã qua Jev rerank khi được phép.
        candidates = ordered[: self._pipeline.retrieval.evidence_count]
        structure = LegalStructureStep(
            self._pool,
            today=today,
            max_evidence=limit,
            allow_pinned_stubs=False,
            enforce_amendment_adjacency=True,
        )
        outcome = await structure.run(candidates, addresses)
        evidence, missing = await self._enrich(outcome.chunks, today=today)
        return LegalSearchOutcome(
            evidence=evidence,
            incomplete_amendments=bool(missing),
            missing_amendment_addresses=missing,
            degraded=bool(reasons),
            degraded_reasons=tuple(reasons),
            rerank_used=rerank_used,
            cost_usd=cost_usd,
        )

    def _today(self) -> date:
        return self._clock.now().astimezone(TIMEZONE).date()

    async def _enrich(
        self,
        chunks: Sequence[EvidenceChunk],
        *,
        today: date,
    ) -> tuple[tuple[SearchEvidence, ...], tuple[str, ...]]:
        if not chunks:
            return (), ()
        chunk_ids = [chunk.chunk_id for chunk in chunks]
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_FACETS_SQL, (chunk_ids,))
            facets = {str(row["chunk_id"]): row for row in await cur.fetchall()}
            await cur.execute(_REPEAL_SQL, (chunk_ids,))
            repeal_by_chunk: dict[str, list[dict[str, object]]] = {chunk_id: [] for chunk_id in chunk_ids}
            for row in await cur.fetchall():
                repeal_by_chunk[str(row["chunk_id"])].append(
                    {
                        "loai": str(row["kind"]),
                        "span": str(row["span"]),
                        "provision_id": row["provision_id"],
                    }
                )
            await cur.execute(_FUTURE_SQL, (chunk_ids,))
            future_by_chunk: dict[str, list[dict[str, object]]] = {chunk_id: [] for chunk_id in chunk_ids}
            for row in await cur.fetchall():
                effective_from: date = row["effective_from"]
                if effective_from <= today:
                    continue
                future_by_chunk[str(row["chunk_id"])].append(
                    {
                        "ngay_ap_dung": effective_from.isoformat(),
                        "ap_dung_cho": row["applies_to"],
                        "van_ban_nguon": row["source_doc"],
                        "provision_id": row["provision_id"],
                        "trich_dan": row["source_quote"],
                        "ghi_chu": row["note"],
                    }
                )
            missing = await self._missing_amendments(cur, chunk_ids)

        evidence: list[SearchEvidence] = []
        for index, chunk in enumerate(chunks, start=1):
            facet = facets.get(chunk.chunk_id, {})
            future_entries = tuple(future_by_chunk.get(chunk.chunk_id, ()))
            future_dates = tuple(dict.fromkeys(str(entry["ngay_ap_dung"]) for entry in future_entries))
            partial_spans = repeal_by_chunk.get(chunk.chunk_id, [])
            evidence.append(
                SearchEvidence(
                    n=index,
                    chunk_id=chunk.chunk_id,
                    loi_dan=str(facet.get("header") or ""),
                    noi_dung=chunk.noi_dung,
                    doc_id=chunk.doc_id,
                    so_hieu=chunk.so_hieu,
                    dia_chi=chunk.dia_chi,
                    loai_van_ban=chunk.loai_van_ban,
                    nhan=chunk.nhan,
                    dieu=chunk.dieu,
                    khoan=chunk.khoan,
                    diem=chunk.diem,
                    trang_thai=str(facet.get("doc_status") or ""),
                    hieu_luc=chunk.hieu_luc,
                    ngay_hieu_luc=chunk.ngay_hieu_luc,
                    ngay_ap_dung=future_dates,
                    hieu_luc_tung_phan={"co_phan_bi_bai_bo": bool(partial_spans), "phan_bi_bai_bo": partial_spans},
                    hieu_luc_tuong_lai=future_entries,
                    ghi_chu=("visual_only", *chunk.ghi_chu) if chunk.visual_only else chunk.ghi_chu,
                )
            )
        return tuple(evidence), missing

    @staticmethod
    async def _missing_amendments(cur, chunk_ids: Sequence[str]) -> tuple[str, ...]:
        await cur.execute(_REQUIRED_AMENDMENTS_SQL, (list(chunk_ids),))
        present = set(chunk_ids)
        missing: list[str] = []
        for row in await cur.fetchall():
            resolved = str(row["resolved_chunk_id"])
            if resolved in present:
                continue
            address = format_dia_chi(row["number"], chunk_address(resolved))
            if address not in missing:
                missing.append(address)
        return tuple(missing)
