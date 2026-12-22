"""Nạp corpus_v2 thật vào PostgreSQL: số liệu, bảng tra cứu và BM25 qua HTTP (P2-02..P2-05)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import (
    CorpusDataset,
    CorpusVersionMismatchError,
    load_dataset,
)
from traffic_law_chatbot.corpus.loader import load_corpus
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.retrieval.search import verify_corpus_meta
from traffic_law_chatbot.retrieval.structure import LegalStructureStep

EXPECTED_COUNTS = {"documents": 50, "provisions": 32040, "chunks": 3190, "relations": 4947}


@pytest.fixture(scope="module")
def corpus_dir() -> Path:
    return Settings().resolved_corpus_dir()


@pytest.fixture(scope="module")
def dataset(corpus_dir: Path) -> CorpusDataset:
    return load_dataset(corpus_dir)


@pytest.fixture(scope="module")
def loaded_corpus(test_database_url: str, corpus_dir: Path) -> str:
    result = load_corpus(test_database_url, corpus_dir, force=True)
    assert result.status == "loaded"
    return test_database_url


@pytest.fixture(scope="module")
def corpus_client(loaded_corpus: str) -> Iterator[TestClient]:
    app = create_app(settings=Settings(database_url=loaded_corpus))
    with TestClient(app) as client:
        yield client


def test_loader_writes_declared_rows_and_version_stamp(loaded_corpus: str, dataset: CorpusDataset) -> None:
    with psycopg.connect(loaded_corpus) as conn:
        counts = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in EXPECTED_COUNTS}
        assert counts == EXPECTED_COUNTS
        version, manifest_sha256, built_at, declared = conn.execute(
            "SELECT dataset_version, manifest_sha256, built_at, counts FROM corpus_meta"
        ).fetchone()
        assert (version, manifest_sha256) == (dataset.dataset_version, dataset.manifest_sha256)
        assert built_at.isoformat() == dataset.dataset["built_at"]
        assert declared["chunks"] == EXPECTED_COUNTS["chunks"]
        assert conn.execute("SELECT count(*) FROM documents WHERE part_of IS NOT NULL").fetchone()[0] == 21
        # Vector phải khớp đúng hàng của `chunks.npy` (không lệch thứ tự, không mất độ chính xác).
        for row in (0, dataset.embeddings.rows - 1):
            chunk_id = dataset.chunks[row]["chunk_id"]
            stored = conn.execute("SELECT embedding::text FROM chunks WHERE chunk_id = %s", (chunk_id,)).fetchone()[0]
            actual = [float(value) for value in stored.strip("[]").split(",")]
            assert actual == pytest.approx(dataset.embeddings.row(row), abs=1e-6)


def test_loading_again_skips_when_corpus_meta_matches(loaded_corpus: str, corpus_dir: Path) -> None:
    assert load_corpus(loaded_corpus, corpus_dir).status == "skipped"


def test_lookup_tables_persist_adr0007_resolution(loaded_corpus: str) -> None:
    with psycopg.connect(loaded_corpus) as conn:
        resolution = dict(conn.execute("SELECT resolution, count(*) FROM amendment_links GROUP BY 1").fetchall())
        assert resolution == {"exact": 210, "parent": 66, "children": 92, "none": 287}
        edges = conn.execute(
            "SELECT count(DISTINCT (chunk_id, source_id)) FROM amendment_links WHERE link_kind = 'active'"
        ).fetchone()[0]
        unresolved = conn.execute(
            "SELECT count(*) FROM amendment_links WHERE link_kind = 'active' AND resolved_chunk_id IS NULL"
        ).fetchone()[0]
        assert (edges, unresolved) == (253, 0)
        assert dict(conn.execute("SELECT kind, count(*) FROM repeal_spans GROUP BY 1").fetchall()) == {
            "stub": 14,
            "phrase": 6,
            "provision": 12,
        }
        applies_to = dict(conn.execute("SELECT applies_to, count(*) FROM future_effectivity GROUP BY 1").fetchall())
        assert applies_to == {"effectivity": 6, "content": 32}
        # Alias lưu đã gập dấu đúng hàm `fold_vietnamese()` của database (P3 dùng lại hàm này).
        assert conn.execute("SELECT count(*) FROM doc_aliases WHERE alias <> fold_vietnamese(alias)").fetchone()[0] == 0
        assert conn.execute("SELECT doc_id FROM doc_aliases WHERE alias = 'nd 158'").fetchall() == [
            ("58/VBHN-BXD@2026-07-02",)
        ]


@pytest.mark.parametrize(
    ("fine", "deduction"),
    [
        ("Điều7.Khoản7", "Điều7.Khoản13"),
        ("Điều32.Khoản14.Điểme", "Điều32.Khoản21.Điểmb"),
        ("Điều6.Khoản3.Điểma", None),  # Chỉ điểm h, i cùng khoản bị trừ điểm.
    ],
)
def test_fine_evidence_follows_only_applicable_point_deductions(
    loaded_corpus: str, fine: str, deduction: str | None
) -> None:
    doc = "168/2024/NĐ-CP:"
    candidates = [doc + fine, *(doc + "Điều7.Khoản1.Điểm" + letter for letter in "abcdđghik")]

    async def check() -> None:
        async with create_pool(loaded_corpus) as pool:
            outcome = await LegalStructureStep(pool).run(candidates)
        expected = candidates if deduction is None else [doc + fine, doc + deduction, *candidates[1:-1]]
        assert [chunk.chunk_id for chunk in outcome.chunks] == expected
        assert [chunk.n for chunk in outcome.chunks] == list(range(1, 11))

    asyncio.run(check())


def test_v2_weight_keeps_attached_thousands(loaded_corpus: str) -> None:
    async def check() -> None:
        async with create_pool(loaded_corpus) as pool:
            evidence = await LegalStructureStep(pool).run(["47/2024/TT-BGTVT:Điều22.Khoản2"])
        assert "1.000kg" in evidence.chunks[0].noi_dung
        assert check_citations("Sức nâng từ 1.000 kg [1].", evidence.chunks).status == "answer"
        wrong = check_citations("Sức nâng từ 1.999kg [1].", evidence.chunks)
        assert [(e.kind, e.text) for e in wrong.soft_errors] == [("con_so_khong_khop", "1.999")]

    asyncio.run(check())


def test_existing_deduction_stays_unique_when_ranked_before_fine(loaded_corpus: str) -> None:
    candidates = ["168/2024/NĐ-CP:Điều7.Khoản13", "168/2024/NĐ-CP:Điều7.Khoản7"]

    async def check() -> None:
        async with create_pool(loaded_corpus) as pool:
            outcome = await LegalStructureStep(pool).run(candidates)
        assert [chunk.chunk_id for chunk in outcome.chunks] == candidates

    asyncio.run(check())


def test_app_fails_fast_when_corpus_meta_is_missing(loaded_corpus: str, corpus_dir: Path) -> None:
    with psycopg.connect(loaded_corpus) as conn:
        conn.execute("DELETE FROM corpus_meta")
    try:
        app = create_app(settings=Settings(database_url=loaded_corpus, corpus_dir=corpus_dir))
        with pytest.raises(CorpusVersionMismatchError, match="corpus_meta rỗng"), TestClient(app):
            pass
    finally:
        assert load_corpus(loaded_corpus, corpus_dir).status == "loaded"


def test_corpus_v2_rejects_mismatched_corpus_v3_mount(loaded_corpus: str, corpus_v3_dir: Path) -> None:
    async def check() -> None:
        async with create_pool(loaded_corpus) as pool:
            with pytest.raises(CorpusVersionMismatchError, match="corpus_meta"):
                await verify_corpus_meta(pool, corpus_v3_dir)

    asyncio.run(check())


def test_app_fails_fast_when_corpus_meta_differs(loaded_corpus: str, dataset: CorpusDataset) -> None:
    with psycopg.connect(loaded_corpus) as conn:
        conn.execute("UPDATE corpus_meta SET manifest_sha256 = 'deadbeef'")
    try:
        app = create_app(settings=Settings(database_url=loaded_corpus))
        with pytest.raises(CorpusVersionMismatchError), TestClient(app):
            pass
    finally:
        with psycopg.connect(loaded_corpus) as conn:
            conn.execute("UPDATE corpus_meta SET manifest_sha256 = %s", (dataset.manifest_sha256,))


def test_search_index_drops_only_repealed_stub_chunks(corpus_client: TestClient, loaded_corpus: str) -> None:
    with psycopg.connect(loaded_corpus) as conn:
        stub_chunks = conn.execute("SELECT chunk_id FROM repeal_spans WHERE kind = 'stub'").fetchall()
    assert corpus_client.app.state.document_search.indexed_chunks == EXPECTED_COUNTS["chunks"] - len(stub_chunks)

    hits = corpus_client.get("/api/documents/search", params={"q": "điều 83 được bãi bỏ"}).json()
    assert hits
    assert not any(hit["doc_id"] == "49/VBHN-VPQH@2026-03-17" and hit["dia_chi"].endswith("Điều 83") for hit in hits)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("mũ bảo hiểm", ("168/2024/NĐ-CP", "168/2024/NĐ-CP, Điều 7, Khoản 2, Điểm h")),
        ("nồng độ cồn vượt quá 50 miligam trên 100 mililít máu", ("168/2024/NĐ-CP", "168/2024/NĐ-CP, Điều 7, Khoản 8")),
        ("chi phí khám sức khỏe cho người lái xe", ("36/2024/TT-BYT", "36/2024/TT-BYT, Điều 6")),
    ],
)
def test_search_returns_expected_articles_within_top_20(
    corpus_client: TestClient, query: str, expected: tuple[str, str]
) -> None:
    hits = corpus_client.get("/api/documents/search", params={"q": query}).json()
    assert hits
    addresses = {(hit["doc_id"], hit["dia_chi"]) for hit in hits}
    assert expected in addresses
    assert [hit["score"] for hit in hits] == sorted((hit["score"] for hit in hits), reverse=True)
    assert all(hit["score"] > 0 for hit in hits)


def test_search_falls_back_to_unaccented_index_for_ascii_query(corpus_client: TestClient) -> None:
    accented = corpus_client.get("/api/documents/search", params={"q": "nồng độ cồn"}).json()
    plain = corpus_client.get("/api/documents/search", params={"q": "nong do con"}).json()
    assert accented and plain
    assert any("nồng độ cồn" in hit["snippet"] for hit in plain)


def test_search_expands_abbreviations_from_query_normalization(corpus_client: TestClient) -> None:
    hits = corpus_client.get("/api/documents/search", params={"q": "gplx"}).json()
    assert hits
    assert any("giấy phép lái xe" in hit["snippet"] for hit in hits)
