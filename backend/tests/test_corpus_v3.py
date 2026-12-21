"""Kiểm toàn vẹn, bộ nạp và nghiệm thu `corpus_v3` (QCVN 41:2024/BGTVT, ADR-0014)."""

from __future__ import annotations

import asyncio
import json
import os
from array import array
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import DEFAULT_CORPUS_DIR, Settings
from traffic_law_chatbot.corpus.build_v3 import verify_qcvn_chunks_citation_check
from traffic_law_chatbot.corpus.integrity import (
    EXPECTED_V3_VISUAL_ONLY_ITEMS,
    QCVN_DOC_ID,
    QCVN_PART5_REL_PATH,
    CorpusDataset,
    CorpusIntegrityError,
    CorpusVersionMismatchError,
    _verify_v3_qcvn41,
    load_dataset,
)
from traffic_law_chatbot.corpus.loader import TRUNCATE_SQL, load_corpus
from traffic_law_chatbot.corpus.npy import read_npy, write_npy
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.retrieval.search import verify_corpus_meta

CORPUS_V3_DIR = DEFAULT_CORPUS_DIR.parent / "corpus_v3"
HAS_CORPUS_V3_DATA = (CORPUS_V3_DIR / "data" / "chunks.jsonl").is_file()


def _require_corpus_v3() -> Path:
    if not HAS_CORPUS_V3_DATA:
        if os.environ.get("REQUIRE_CORPUS_V3") == "1":
            pytest.fail(f"REQUIRE_CORPUS_V3=1 nhưng thiếu dữ liệu tại {CORPUS_V3_DIR}")
        pytest.skip(f"Chưa có dữ liệu nặng corpus_v3 trên đĩa: {CORPUS_V3_DIR}")
    return CORPUS_V3_DIR


def test_write_and_read_npy_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sample.npy"
    values = array("f", [0.25, -0.5, 0.75, 1.0, 0.0, -1.0])
    write_npy(path, values, (2, 3))
    loaded = read_npy(path)
    assert loaded.shape == (2, 3)
    assert loaded.dtype == "<f4"
    assert loaded.row(0) == pytest.approx([0.25, -0.5, 0.75])
    assert loaded.row(1) == pytest.approx([1.0, 0.0, -1.0])


def test_load_dataset_rejects_unsupported_version(tmp_path: Path) -> None:
    (tmp_path / "dataset.json").write_text(json.dumps({"version": "4.0"}), encoding="utf-8")
    with pytest.raises(CorpusIntegrityError, match="chỉ hỗ trợ"):
        load_dataset(tmp_path)


def test_verify_v3_qcvn41_enforces_adr0014_guards(tmp_path: Path) -> None:
    part5 = tmp_path / QCVN_PART5_REL_PATH
    part5.parent.mkdir(parents=True, exist_ok=True)
    part5.write_bytes(b"wrong-bytes")
    docs = ({"doc_id": QCVN_DOC_ID, "sources": [QCVN_PART5_REL_PATH]},)
    dataset = {
        "qcvn41": {
            "doc_id": QCVN_DOC_ID,
            "chunks_total": 1,
            "chunks_text": 1,
            "chunks_table": 0,
            "chunks_visual_only": 0,
        }
    }
    with pytest.raises(CorpusIntegrityError, match="SHA-256"):
        _verify_v3_qcvn41(dataset, tmp_path, docs, ())


@pytest.fixture(scope="module")
def corpus_v3_dir() -> Path:
    return _require_corpus_v3()


@pytest.fixture(scope="module")
def dataset_v3(corpus_v3_dir: Path) -> CorpusDataset:
    return load_dataset(corpus_v3_dir)


@pytest.fixture(scope="module")
def loaded_corpus_v3(test_database_url: str, corpus_v3_dir: Path) -> Iterator[str]:
    result = load_corpus(test_database_url, corpus_v3_dir, force=True)
    assert result.status == "loaded"
    try:
        yield test_database_url
    finally:
        # Dọn corpus_v3 khỏi DB dùng chung để các module test sau (mặc định corpus_v2) không vướng corpus_meta 3.0.
        with psycopg.connect(test_database_url) as conn, conn.transaction():
            conn.execute(TRUNCATE_SQL)


@pytest.fixture(scope="module")
def corpus_v3_client(loaded_corpus_v3: str, corpus_v3_dir: Path) -> Iterator[TestClient]:
    app = create_app(settings=Settings(database_url=loaded_corpus_v3, corpus_dir=corpus_v3_dir))
    with TestClient(app) as client:
        yield client


def test_corpus_v3_integrity_and_adr0014_invariants(dataset_v3: CorpusDataset) -> None:
    assert dataset_v3.dataset_version == "3.0"
    assert (len(dataset_v3.documents), len(dataset_v3.provisions), len(dataset_v3.relations)) == (50, 32040, 4947)
    assert dataset_v3.counts["source_files"] == 66

    qcvn_chunks = [c for c in dataset_v3.chunks if c["doc_id"] == QCVN_DOC_ID and str(c["kind"]).startswith("qcvn_")]
    assert len(qcvn_chunks) == dataset_v3.dataset["qcvn41"]["chunks_total"]
    assert len({c["provision_id"] for c in qcvn_chunks if c.get("visual_only")}) == EXPECTED_V3_VISUAL_ONLY_ITEMS
    assert max(c["n_tokens"] for c in qcvn_chunks) <= 768

    # Hai đoạn Phụ lục K phải được tách nhỏ dưới ngưỡng mềm 512 token (ADR-0014 §3).
    k1_parts = [c for c in qcvn_chunks if c["provision_id"] == f"{QCVN_DOC_ID}:QCVN41:3760"]
    k2_parts = [c for c in qcvn_chunks if c["provision_id"] == f"{QCVN_DOC_ID}:QCVN41:4050"]
    assert len(k1_parts) >= 2 and all(c["n_tokens"] <= 512 and c["part"] == "split" for c in k1_parts)
    assert len(k2_parts) >= 2 and all(c["n_tokens"] <= 512 and c["part"] == "split" for c in k2_parts)

    # Quét Kiểm trích dẫn (ADR-0013) toàn bộ đoạn trích QCVN 41 mới: 0 ngoại lệ.
    verify_qcvn_chunks_citation_check(qcvn_chunks)


def test_corpus_v3_loader_and_pgvector_round_trip(loaded_corpus_v3: str, dataset_v3: CorpusDataset) -> None:
    with psycopg.connect(loaded_corpus_v3) as conn:
        assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == len(dataset_v3.chunks)
        version, manifest_sha256 = conn.execute(
            "SELECT dataset_version, manifest_sha256 FROM corpus_meta"
        ).fetchone()
        assert (version, manifest_sha256) == ("3.0", dataset_v3.manifest_sha256)

        # Kiểm vector đầu (nền corpus_v2) và vector cuối (QCVN 41 mới).
        for row in (0, 3189, 3190, dataset_v3.embeddings.rows - 1):
            chunk_id = dataset_v3.chunks[row]["chunk_id"]
            stored = conn.execute("SELECT embedding::text FROM chunks WHERE chunk_id = %s", (chunk_id,)).fetchone()[0]
            actual = [float(v) for v in stored.strip("[]").split(",")]
            assert actual == pytest.approx(dataset_v3.embeddings.row(row), abs=1e-6)

        # Bảng tra cứu ADR-0007 giữ nguyên bất biến.
        resolution = dict(conn.execute("SELECT resolution, count(*) FROM amendment_links GROUP BY 1").fetchall())
        assert resolution == {"exact": 210, "parent": 66, "children": 92, "none": 287}
        assert dict(conn.execute("SELECT kind, count(*) FROM repeal_spans GROUP BY 1").fetchall()) == {
            "stub": 14,
            "phrase": 6,
            "provision": 12,
        }

    # Nạp lại không có --force phải bỏ qua an toàn.
    assert load_corpus(loaded_corpus_v3, dataset_v3.root).status == "skipped"


def test_corpus_v3_rejects_mismatched_corpus_v2_mount(loaded_corpus_v3: str) -> None:
    async def check() -> None:
        pool = create_pool(loaded_corpus_v3)
        await pool.open()
        try:
            with pytest.raises(CorpusVersionMismatchError):
                await verify_corpus_meta(pool, DEFAULT_CORPUS_DIR)
        finally:
            await pool.close()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("query", "expected_doc_id", "expected_dia_chi"),
    [
        # Không thoái lui truy hồi corpus_v2.
        ("mũ bảo hiểm", "168/2024/NĐ-CP", "168/2024/NĐ-CP, Điều 7, Khoản 2, Điểm h"),
        # QCVN 41 phần chữ & công thức (1) đã khôi phục.
        ("biển P.107a cấm xe ô tô khách", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:1706"),
        ("L = V²W / 155 biến đổi bề rộng mặt đường", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:2866"),
        # Phụ lục P bảng thông số & Bảng N mã cao tốc.
        ("IE.450a thông số kỹ thuật", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:P.1.IE.450a"),
        ("CT.15 mã hiệu đường cao tốc", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:Bang:N"),
        # Phụ lục M bảng z(mm) và mục visual_only.
        ("I.440 z(mm) 56.25", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:M.4.z.i440"),
        ("W.229 máy bay lên xuống", QCVN_DOC_ID, f"{QCVN_DOC_ID}, QCVN41:M.2.W.229"),
    ],
)
def test_corpus_v3_bm25_search_hits_qcvn41_and_preserves_v2(
    corpus_v3_client: TestClient,
    query: str,
    expected_doc_id: str,
    expected_dia_chi: str,
) -> None:
    hits = corpus_v3_client.get("/api/documents/search", params={"q": query}).json()
    assert hits, f"Không có kết quả tìm kiếm cho {query!r}"
    addresses = {(hit["doc_id"], hit["dia_chi"]) for hit in hits}
    assert (expected_doc_id, expected_dia_chi) in addresses, (
        f"Không tìm thấy {(expected_doc_id, expected_dia_chi)!r} trong top hits của {query!r}: {list(addresses)[:5]}"
    )
