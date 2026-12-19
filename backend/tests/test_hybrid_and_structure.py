"""Truy hồi lai (RRF), `PgVectorStore` và `LegalStructureStep` trên PostgreSQL thật."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from tests.fakes import FakeEmbeddingClient
from traffic_law_chatbot.db.vector import PgVectorStore, VectorHit
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.generator import build_generator_messages
from traffic_law_chatbot.pipeline.types import LegalAddress
from traffic_law_chatbot.retrieval.bm25 import Bm25Params
from traffic_law_chatbot.retrieval.hybrid import hybrid_retrieve
from traffic_law_chatbot.retrieval.search import Bm25DocumentSearch
from traffic_law_chatbot.retrieval.structure import LegalStructureStep

DOC_160 = "160/2024/NĐ-CP"
DOC_100 = "100/2019/NĐ-CP"
DOC_82 = "82/2024/TT-BCA"
DOC_94 = "94/2026/NĐ-CP"
DOC_168 = "168/2024/NĐ-CP"
DOC_336 = "336/2025/NĐ-CP"
DOC_37 = "37/2026/TT-BCA"
DOC_REPEALED = "49/VBHN-VPQH"
DOC_CORPUS = "TEST-CORPUS"


def _vector(values: Sequence[float]) -> str:
    padded = _embedding(values)
    return "[" + ",".join(repr(float(value)) for value in padded) + "]"


def _embedding(values: Sequence[float]) -> list[float]:
    return [*values, *([0.0] * (1024 - len(values)))]


def _insert_document(conn, doc_id: str, *, status: str, status_note: str, loaded: bool, index: bool) -> None:
    conn.execute(
        """
        INSERT INTO documents (doc_id, number, type, kind, label, title, issued, effective, status,
                               status_note, "index", loaded)
        VALUES (%s, %s, %s, %s, %s, NULL, '2026-01-01', '2026-07-01', %s, %s, %s, %s)
        """,
        (
            doc_id,
            doc_id,
            "thong-tu" if doc_id.endswith("TT-BCA") else "nghi-dinh",
            "Thông tư" if doc_id.endswith("TT-BCA") else "Nghị định",
            f"Văn bản {doc_id}",
            status,
            status_note,
            index,
            loaded,
        ),
    )


def _insert_chunk(
    conn,
    chunk_id: str,
    *,
    doc_id: str,
    header: str,
    body: str,
    kind: str = "clause",
    status: str = "con_hieu_luc",
    embedding: str | None = None,
) -> None:
    text = f"{header}\n{body}" if body else header
    conn.execute(
        """
        INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, part, header, body, text,
                            n_tokens, status, embedding)
        VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, 12, %s, %s::vector)
        """,
        (chunk_id, chunk_id, doc_id, kind, header, body, text, status, embedding or _vector([0.0])),
    )


def _seed(conn) -> None:
    _insert_document(conn, DOC_160, status="repealed", status_note="bị 94/2026/NĐ-CP bãi bỏ", loaded=False, index=False)
    _insert_document(
        conn, DOC_100, status="in-force-amended", status_note="336/2025 bãi bỏ một số điều", loaded=False, index=False
    )
    _insert_document(
        conn, DOC_82, status="in-force-amended", status_note="37/2026 sửa đổi Chương II", loaded=False, index=False
    )

    _insert_document(conn, DOC_94, status="in-force", status_note="", loaded=True, index=True)
    _insert_chunk(
        conn,
        f"{DOC_94}:Điều41",
        doc_id=DOC_94,
        kind="article",
        header=f"{DOC_94}\nĐiều 41. Hiệu lực thi hành",
        body="2. Nghị định này bãi bỏ Nghị định số 160/2024/NĐ-CP ngày 18 tháng 12 năm 2024.",
    )

    _insert_document(conn, DOC_168, status="in-force-amended", status_note="", loaded=True, index=True)
    for clause in range(1, 3):
        _insert_chunk(
            conn,
            f"{DOC_168}:Điều52.Khoản{clause}",
            doc_id=DOC_168,
            header=f"{DOC_168}\nĐiều 52. Sửa đổi Nghị định số 100/2019/NĐ-CP",
            body=f"{clause}. Sửa đổi, bổ sung điểm, khoản của 100/2019/NĐ-CP.",
        )
    for clause in range(1, 6):
        _insert_chunk(
            conn,
            f"{DOC_168}:Điều6.Khoản{clause}",
            doc_id=DOC_168,
            header=f"{DOC_168}\nĐiều 6. Xử phạt người điều khiển xe",
            body=f"{clause}. Phạt tiền người điều khiển xe vi phạm.",
        )

    _insert_document(conn, DOC_336, status="in-force", status_note="", loaded=True, index=True)
    _insert_chunk(
        conn,
        f"{DOC_336}:Điều25",
        doc_id=DOC_336,
        kind="article",
        header=f"{DOC_336}\nĐiều 25. Bãi bỏ một số điều, khoản, điểm của 100/2019/NĐ-CP",
        body="1. Bãi bỏ một số điều, khoản, điểm của Nghị định số 100/2019/NĐ-CP.",
    )

    _insert_document(conn, DOC_37, status="in-force", status_note="", loaded=True, index=True)
    for article in (1, 2):
        _insert_chunk(
            conn,
            f"{DOC_37}:Điều{article}",
            doc_id=DOC_37,
            kind="article",
            header=f"{DOC_37}\nĐiều {article}. Sửa đổi Thông tư số 79/2024/TT-BCA",
            body=f"Điều {article}. Sửa đổi Thông tư số 79/2024/TT-BCA.",
        )

    _insert_document(conn, DOC_REPEALED, status="repealed", status_note="", loaded=True, index=True)
    _insert_chunk(
        conn,
        f"{DOC_REPEALED}:Điều83",
        doc_id=DOC_REPEALED,
        kind="article",
        header=f"{DOC_REPEALED}\nĐiều 83. (Được bãi bỏ)",
        body="",
    )

    _insert_document(conn, DOC_CORPUS, status="in-force", status_note="", loaded=True, index=True)
    for clause in range(1, 13):
        _insert_chunk(
            conn,
            f"{DOC_CORPUS}:Điều1.Khoản{clause}",
            doc_id=DOC_CORPUS,
            header=f"{DOC_CORPUS}\nĐiều 1. Quy định chung",
            body=f"{clause}. Nội dung khoản {clause}.",
        )

    # Vector test: hai chunk trùng hướng, một chunk bị loại vì là stub.
    _insert_document(conn, "VEC-DOC", status="in-force", status_note="", loaded=True, index=True)
    _insert_chunk(conn, "VEC-DOC:Điều1", doc_id="VEC-DOC", header="VEC-DOC", body="a", embedding=_vector([1.0]))
    _insert_chunk(
        conn,
        "VEC-DOC:Điều2",
        doc_id="VEC-DOC",
        header="VEC-DOC (Được bãi bỏ)",
        body="",
        embedding=_vector([0.0, 1.0]),
    )
    _insert_chunk(conn, "VEC-DOC:Điều3", doc_id="VEC-DOC", header="VEC-DOC", body="c", embedding=_vector([0.0, 1.0]))
    _insert_chunk(
        conn, "VEC-DOC:Điều4", doc_id="VEC-DOC", header="VEC-DOC", body="d", embedding=_vector([0.0, 0.0, 1.0])
    )

    conn.execute(
        "INSERT INTO repeal_spans (chunk_id, provision_id, span, kind) VALUES (%s, %s, '', 'stub')",
        (f"{DOC_REPEALED}:Điều83", f"{DOC_REPEALED}:Điều83"),
    )
    conn.execute(
        "INSERT INTO repeal_spans (chunk_id, provision_id, span, kind) VALUES (%s, %s, '', 'stub')",
        ("VEC-DOC:Điều2", "VEC-DOC:Điều2"),
    )
    conn.execute(
        """
        INSERT INTO relations (level, kind, source_doc, source_id, target_doc, note)
        VALUES ('document', 'repeal', %s, NULL, %s, 'Điều 41 khoản 2: bãi bỏ 160/2024'),
               ('provision', 'tham_chieu', %s, %s, %s, 'đích ngoài corpus'),
               ('document', 'repeal', %s, NULL, %s, 'Điều 25 bãi bỏ một số điều'),
               ('document', 'amend', %s, NULL, %s, 'Chương II; 82/2024 ngoài phạm vi index v1')
        """,
        (
            DOC_94,
            DOC_160,
            DOC_168,
            f"{DOC_168}:Điều52.Khoản1",
            DOC_100,
            DOC_336,
            DOC_100,
            DOC_37,
            DOC_82,
        ),
    )


@pytest.fixture
def structure_database(test_database_url: str):
    with psycopg.connect(test_database_url) as conn:
        conn.execute("TRUNCATE relations, documents CASCADE")
        _seed(conn)
        conn.commit()
    return test_database_url


def _run_with_pool(database_url: str, action):
    async def runner():
        pool = AsyncConnectionPool(database_url, min_size=1, max_size=2, open=False)
        await pool.open()
        try:
            return await action(pool)
        finally:
            await pool.close()

    return asyncio.run(runner())


def _addresses(*doc_ids: str, dieu: str | None = None) -> tuple[LegalAddress, ...]:
    return (LegalAddress(raw=" ".join(doc_ids), resolved_doc_ids=doc_ids, dieu=dieu),)


# ---------------------------------------------------------------------------
# PgVectorStore
# ---------------------------------------------------------------------------


class _FakeCursor:
    def __init__(self, rows, sink):
        self._rows = rows
        self._sink = sink

    async def execute(self, query, params):
        self._sink.append((query, params))

    async def fetchall(self):
        return self._rows


class _CursorContext:
    def __init__(self, cursor):
        self._cursor = cursor

    async def __aenter__(self):
        return self._cursor

    async def __aexit__(self, *exc_info):
        return False


class _FakeConnection:
    def __init__(self, rows, sink):
        self._rows = rows
        self._sink = sink

    def cursor(self, row_factory=None):
        return _CursorContext(_FakeCursor(self._rows, self._sink))


class _ConnectionContext:
    def __init__(self, connection):
        self._connection = connection

    async def __aenter__(self):
        return self._connection

    async def __aexit__(self, *exc_info):
        return False


class _FakePool:
    def __init__(self, rows):
        self.rows = rows
        self.calls: list[tuple[str, object]] = []

    def connection(self):
        return _ConnectionContext(_FakeConnection(self.rows, self.calls))


def test_pgvector_store_uses_one_sql_for_all_query_vectors() -> None:
    rows = [
        {"query_index": 1, "chunk_id": "a", "distance": 0.1},
        {"query_index": 1, "chunk_id": "b", "distance": 0.2},
        {"query_index": 2, "chunk_id": "c", "distance": 0.0},
    ]
    pool = _FakePool(rows)
    hits = asyncio.run(PgVectorStore(pool).search([[1.0, 0.0], [0.0, 1.0]], limit=5))

    assert len(pool.calls) == 1
    query, params = pool.calls[0]
    assert "unnest" in query.lower() and "with ordinality" in query.lower()
    assert [hit.query_index for hit in hits] == [0, 0, 1]
    assert [hit.chunk_id for hit in hits] == ["a", "b", "c"]
    assert params[1] == 5


def test_pgvector_store_excludes_stub_and_keeps_query_order(structure_database: str) -> None:
    async def action(pool: AsyncConnectionPool):
        store = PgVectorStore(pool)
        return await store.search(
            (_embedding([1.0]), _embedding([0.0, 1.0]), _embedding([0.0, 0.0, 1.0])),
            limit=2,
        )

    hits = _run_with_pool(structure_database, action)
    by_query: dict[int, list[str]] = {}
    for hit in hits:
        by_query.setdefault(hit.query_index, []).append(hit.chunk_id)

    assert sorted(by_query) == [0, 1, 2]
    assert by_query[0][0] == "VEC-DOC:Điều1"
    assert by_query[1][0] == "VEC-DOC:Điều3"
    assert by_query[2][0] == "VEC-DOC:Điều4"
    assert "VEC-DOC:Điều2" not in {hit.chunk_id for hit in hits}


# ---------------------------------------------------------------------------
# Hybrid RRF
# ---------------------------------------------------------------------------


class _FakeSearch:
    def __init__(self, mapping: dict[str, list[tuple[str, float]]]):
        self._mapping = mapping

    async def rank_chunks(self, query: str, *, limit: int) -> Sequence[tuple[str, float]]:
        return self._mapping.get(query, [])


class _FakeVectorStore:
    def __init__(self, hits: Sequence[VectorHit], error: Exception | None = None):
        self._hits = list(hits)
        self._error = error

    async def search(self, vectors: Sequence[Sequence[float]], *, limit: int) -> Sequence[VectorHit]:
        if self._error is not None:
            raise self._error
        return self._hits


def test_hybrid_retrieve_fuses_bm25_and_dense_with_rrf() -> None:
    search = _FakeSearch({"nồng độ cồn": [("a", 9.0), ("b", 8.0)]})
    vector_store = _FakeVectorStore(
        [VectorHit(query_index=0, chunk_id="b", score=0.9), VectorHit(query_index=0, chunk_id="c", score=0.8)]
    )
    embedding = FakeEmbeddingClient()

    outcome = asyncio.run(
        hybrid_retrieve(
            ["nồng độ cồn"],
            embedding_client=embedding,
            document_search=search,
            vector_store=vector_store,
            rrf_k=60,
        )
    )

    # b = 1/62 + 1/61 > a = 1/61 > c = 1/62
    assert outcome.candidates == ("b", "a", "c")
    assert outcome.degraded is False


def test_hybrid_retrieve_preserves_existing_degraded_reason() -> None:
    search = _FakeSearch({"nồng độ cồn": [("a", 9.0)]})
    vector_store = _FakeVectorStore([])
    embedding = FakeEmbeddingClient(error=RuntimeError("embedding down"))

    outcome = asyncio.run(
        hybrid_retrieve(
            ["nồng độ cồn"],
            embedding_client=embedding,
            document_search=search,
            vector_store=vector_store,
            degraded_reasons=("rerank_khong_kha_dung",),
        )
    )

    assert outcome.degraded is True
    assert outcome.degraded_reasons == ("rerank_khong_kha_dung", "dense_khong_kha_dung")
    assert outcome.candidates == ("a",)


def test_hybrid_retrieve_embeds_all_queries_in_one_batch() -> None:
    class _RecordingEmbedding(FakeEmbeddingClient):
        def __init__(self):
            super().__init__()
            self.batches: list[list[str]] = []

        async def embed(self, texts):
            self.batches.append(list(texts))
            return await super().embed(texts)

    embedding = _RecordingEmbedding()
    search = _FakeSearch({"một": [("a", 1.0)], "hai": [("b", 1.0)]})
    outcome = asyncio.run(
        hybrid_retrieve(
            ["một", "hai"],
            embedding_client=embedding,
            document_search=search,
            vector_store=_FakeVectorStore([]),
        )
    )

    assert embedding.batches == [["một", "hai"]]
    assert set(outcome.candidates) == {"a", "b"}


def test_bm25_rank_chunks_returns_chunk_ids_by_score() -> None:
    rows = [
        {
            "chunk_id": "doc:Điều1",
            "doc_id": "doc",
            "number": "doc",
            "title": "doc",
            "status": "con_hieu_luc",
            "header": "Điều 1. Nồng độ cồn",
            "body": "nồng độ cồn vượt quá quy định",
            "text": "nồng độ cồn vượt quá quy định",
        }
    ]
    search = Bm25DocumentSearch.from_rows(rows, params=Bm25Params(), rules=())
    ranked = asyncio.run(search.rank_chunks("nồng độ cồn", limit=5))
    assert ranked and ranked[0][0] == "doc:Điều1"
    assert ranked[0][1] > 0


# ---------------------------------------------------------------------------
# LegalStructureStep
# ---------------------------------------------------------------------------


def _structure(
    database_url: str,
    candidates: Sequence[str],
    addresses: Sequence[LegalAddress],
    **step_kwargs,
):
    async def action(pool: AsyncConnectionPool):
        return await LegalStructureStep(pool, **step_kwargs).run(candidates, addresses)

    return _run_with_pool(database_url, action)


def _link_active_amendment(database_url: str, chunk_id: str, resolved_chunk_id: str, *, source_id: str) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO amendment_links (chunk_id, source_doc, source_id, target_doc, target_id, link_kind,
                                         resolution, resolved_chunk_id, note)
            VALUES (%s, 'TEST', %s, 'TEST', NULL, 'active', 'exact', %s, 'được sửa đổi')
            """,
            (chunk_id, source_id, resolved_chunk_id),
        )
        conn.commit()


def _mark_amended(database_url: str, chunk_id: str) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute("UPDATE chunks SET status = 'bi_sua_doi' WHERE chunk_id = %s", (chunk_id,))
        conn.commit()


def _corpus_chunk(clause: int) -> str:
    return f"{DOC_CORPUS}:Điều1.Khoản{clause}"


def test_metadata_branch_resolves_160_to_in_force_replacement(structure_database: str) -> None:
    outcome = _structure(structure_database, (), _addresses(DOC_160))

    assert [chunk.chunk_id for chunk in outcome.chunks] == [f"{DOC_94}:Điều41"]
    chunk = outcome.chunks[0]
    assert chunk.hieu_luc == "con_hieu_luc"
    assert chunk.so_hieu == DOC_94
    assert any("bãi bỏ" in note for note in chunk.ghi_chu)
    assert outcome.metadata_only is False
    assert outcome.metadata_branch is True


def test_metadata_branch_resolves_100_to_both_amending_documents(structure_database: str) -> None:
    outcome = _structure(structure_database, (), _addresses(DOC_100))

    assert outcome.chunks
    assert {chunk.doc_id for chunk in outcome.chunks} == {DOC_168, DOC_336}
    assert all(chunk.hieu_luc == "con_hieu_luc" for chunk in outcome.chunks)
    assert all(chunk.ghi_chu for chunk in outcome.chunks)


def test_metadata_branch_without_article_pointer_returns_metadata_only(structure_database: str) -> None:
    outcome = _structure(structure_database, (), _addresses(DOC_82))

    assert outcome.chunks == ()
    assert outcome.metadata_only is True
    assert outcome.metadata_branch is True


def test_structure_caps_evidence_at_ten_and_drops_unpinned_tail(structure_database: str) -> None:
    candidates = [f"{DOC_CORPUS}:Điều1.Khoản{clause}" for clause in range(1, 13)]
    outcome = _structure(structure_database, candidates, ())

    assert len(outcome.chunks) == 10
    assert [chunk.chunk_id for chunk in outcome.chunks] == candidates[:10]
    assert [chunk.n for chunk in outcome.chunks] == list(range(1, 11))


def test_stub_is_pinned_only_when_address_is_explicit(structure_database: str) -> None:
    stub_id = f"{DOC_REPEALED}:Điều83"
    without_address = _structure(structure_database, (stub_id,), ())
    assert without_address.chunks == ()

    with_address = _structure(structure_database, (), _addresses(DOC_REPEALED, dieu="Điều83"))
    assert [chunk.chunk_id for chunk in with_address.chunks] == [stub_id]
    assert with_address.chunks[0].hieu_luc == "bi_bai_bo"
    assert with_address.allowed_repealed_chunk_ids == (stub_id,)


def test_article_pin_is_capped_at_four_chunks(structure_database: str) -> None:
    outcome = _structure(structure_database, (), _addresses(DOC_168, dieu="Điều6"))

    assert len(outcome.chunks) == 4
    assert all(chunk.dieu == "Điều 6" for chunk in outcome.chunks)


def test_noi_dung_strips_duplicate_header_line_and_falls_back_to_header(structure_database: str) -> None:
    outcome = _structure(structure_database, (), _addresses(DOC_160))
    chunk = outcome.chunks[0]

    assert chunk.noi_dung.startswith("Điều 41. Hiệu lực thi hành")
    assert "bãi bỏ Nghị định số 160/2024/NĐ-CP" in chunk.noi_dung
    assert chunk.dia_chi == f"Văn bản {DOC_94}, Điều 41"


def test_active_amendment_is_inserted_right_after_amended_chunk(structure_database: str) -> None:
    amended, amendment = _corpus_chunk(2), f"{DOC_37}:Điều1"
    _mark_amended(structure_database, amended)
    _link_active_amendment(structure_database, amended, amendment, source_id="TEST-ACTIVE-1")

    outcome = _structure(
        structure_database,
        [_corpus_chunk(1), amended, _corpus_chunk(3)],
        (),
    )

    assert [chunk.chunk_id for chunk in outcome.chunks] == [
        _corpus_chunk(1),
        amended,
        amendment,
        _corpus_chunk(3),
    ]
    assert [chunk.n for chunk in outcome.chunks] == [1, 2, 3, 4]
    assert outcome.chunks[1].hieu_luc == "bi_sua_doi"
    assert outcome.chunks[2].hieu_luc == "con_hieu_luc"
    assert outcome.chunks[1].ghi_chu


def test_full_evidence_evicts_last_unpinned_chunk_not_pinned_article(structure_database: str) -> None:
    pinned = [f"{DOC_168}:Điều6.Khoản{clause}" for clause in range(1, 5)]
    amendment = f"{DOC_37}:Điều1"
    _link_active_amendment(structure_database, pinned[0], amendment, source_id="TEST-ACTIVE-2")
    candidates = [_corpus_chunk(clause) for clause in range(1, 7)]

    outcome = _structure(structure_database, candidates, _addresses(DOC_168, dieu="Điều6"))

    assert [chunk.chunk_id for chunk in outcome.chunks] == [
        pinned[0],
        amendment,
        pinned[1],
        pinned[2],
        pinned[3],
        *candidates[:5],
    ]
    assert _corpus_chunk(6) not in [chunk.chunk_id for chunk in outcome.chunks]
    assert amendment not in pinned


def test_amended_chunk_at_tail_is_not_evicted(structure_database: str) -> None:
    candidates = [_corpus_chunk(clause) for clause in range(1, 11)]
    amended, amendment = candidates[-1], f"{DOC_37}:Điều1"
    _link_active_amendment(structure_database, amended, amendment, source_id="TEST-ACTIVE-3")

    outcome = _structure(structure_database, candidates, ())

    ids = [chunk.chunk_id for chunk in outcome.chunks]
    assert ids == [*candidates[:8], amended, amendment]
    assert candidates[8] not in ids
    assert ids[-2:] == [amended, amendment]


def test_insertion_is_skipped_when_only_amended_chunk_could_be_evicted(structure_database: str) -> None:
    pinned = [f"{DOC_168}:Điều6.Khoản{clause}" for clause in range(1, 5)]
    amended = _corpus_chunk(1)
    amendment = f"{DOC_37}:Điều1"
    _link_active_amendment(structure_database, amended, amendment, source_id="TEST-ACTIVE-4")

    outcome = _structure(
        structure_database,
        [amended],
        _addresses(DOC_168, dieu="Điều6"),
        max_evidence=5,
    )

    assert [chunk.chunk_id for chunk in outcome.chunks] == [*pinned, amended]
    assert amendment not in [chunk.chunk_id for chunk in outcome.chunks]
    assert [chunk.n for chunk in outcome.chunks] == list(range(1, 6))


def test_structure_pins_deep_repealed_clause_with_footnote_for_generator_and_citation_check(
    structure_database: str,
) -> None:
    doc_id = "55/VBHN-VPQH@2026-03-23"
    clause_7_id = f"{doc_id}:Điều62.Khoản7"
    footnote_text = (
        "36 Khoản này được bãi bỏ theo quy định tại khoản 23 Điều 7 của Luật số 118/2025/QH15 "
        "sửa đổi, bổ sung một số điều của 10 luật có liên quan đến an ninh, trật tự, "
        "có hiệu lực kể từ ngày 01 tháng 7 năm 2026."
    )
    with psycopg.connect(structure_database) as conn:
        _insert_document(conn, doc_id, status="in-force", status_note="", loaded=True, index=True)
        for clause in range(1, 7):
            _insert_chunk(
                conn,
                f"{doc_id}:Điều62.Khoản{clause}",
                doc_id=doc_id,
                header="Luật 36/2024/QH15\nĐiều 62. Cấp, đổi, cấp lại và thu hồi giấy phép lái xe",
                body=f"{clause}. Nội dung khoản {clause}.",
            )
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, part, header, body, text,
                                footnotes, n_tokens, status, embedding)
            VALUES (%s, %s, %s, 'clause', NULL, %s, '7. (được bãi bỏ)', %s, %s::jsonb, 12,
                    'con_hieu_luc', %s::vector)
            """,
            (
                clause_7_id,
                clause_7_id,
                doc_id,
                "Luật 36/2024/QH15\nĐiều 62. Cấp, đổi, cấp lại và thu hồi giấy phép lái xe",
                "Luật 36/2024/QH15\nĐiều 62. Cấp, đổi, cấp lại và thu hồi giấy phép lái xe\n7. (được bãi bỏ)",
                f'[{{"anchor": "Khoản 7", "text": "{footnote_text}"}}]',
                _vector([0.0]),
            ),
        )
        conn.execute(
            """
            INSERT INTO repeal_spans (chunk_id, provision_id, span, kind)
            VALUES (%s, %s, '', 'stub')
            """,
            (clause_7_id, clause_7_id),
        )

    outcome = _structure(
        structure_database,
        [],
        (
            LegalAddress(
                raw="khoản 7 Điều 62 Luật 36/2024/QH15",
                resolved_doc_ids=(doc_id,),
                dieu="Điều62",
                khoan="Khoản7",
            ),
        ),
    )

    assert [chunk.chunk_id for chunk in outcome.chunks] == [clause_7_id]
    assert clause_7_id in outcome.allowed_repealed_chunk_ids
    chunk = outcome.chunks[0]
    assert chunk.hieu_luc == "bi_bai_bo"
    assert any("118/2025/QH15" in note and "khoản 23 Điều 7" in note for note in chunk.ghi_chu)

    messages = build_generator_messages("Văn bản nào bãi bỏ khoản 7 Điều 62 Luật 36/2024/QH15?", outcome.chunks)
    assert "118/2025/QH15" in messages[1].content
    assert "khoản 23 Điều 7" in messages[1].content

    answer = (
        "Kết luận: Khoản 7 Điều 62 bị bãi bỏ theo khoản 23 Điều 7 Luật số 118/2025/QH15 "
        "sửa đổi, bổ sung một số điều của 10 luật, có hiệu lực từ ngày 01 tháng 7 năm 2026 [1]."
    )
    checked = check_citations(
        answer,
        outcome.chunks,
        allowed_repealed_chunk_ids=outcome.allowed_repealed_chunk_ids,
    )
    assert checked.status == "answer"
    assert checked.hard_errors == ()
    assert checked.soft_errors == ()
