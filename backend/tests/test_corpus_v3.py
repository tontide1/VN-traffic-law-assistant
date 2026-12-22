"""Kiểm toàn vẹn, bộ nạp và nghiệm thu `corpus_v3` (QCVN 41:2024/BGTVT, ADR-0014)."""

from __future__ import annotations

import asyncio
import json
from array import array
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from tests.mcp_support import call_tool_sync, make_mcp_app, structured, sync_mcp_client, text_content
from tests.support import (
    alembic_config,
    drop_database,
    recreate_database,
    resolve_test_database,
    with_dbname,
)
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
from traffic_law_chatbot.corpus.loader import load_corpus
from traffic_law_chatbot.corpus.npy import read_npy, write_npy
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.generator import build_generator_messages
from traffic_law_chatbot.retrieval.search import verify_corpus_meta
from traffic_law_chatbot.retrieval.structure import LegalStructureStep

QCVN_TEST_DB_SUFFIX = "_corpus_v3"
QCVN_SEARCH_QUERY = "biển P.107a cấm xe ô tô khách"
QCVN_SEARCH_CHUNK_ID = f"{QCVN_DOC_ID}:QCVN41:1706"
QCVN_SEARCH_DIA_CHI = f"Thông tư {QCVN_DOC_ID}, QCVN41:1706"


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


def _v3_settings(database_url: str, corpus_dir: Path) -> Settings:
    return Settings(
        database_url=database_url,
        corpus_dir=corpus_dir,
        bootstrap_super_admin_email="",
        bootstrap_super_admin_password="",
    )


@pytest.fixture(scope="module")
def corpus_v3_database_url(test_database_url: str) -> Iterator[str]:
    """DB riêng cho nghiệm thu v3: tạo, migrate và xoá khi hết module thay vì sửa DB dùng chung."""
    url, admin_dsn, dbname = resolve_test_database()
    v3_dbname = dbname + QCVN_TEST_DB_SUFFIX
    recreate_database(admin_dsn, v3_dbname)
    v3_url = with_dbname(url, v3_dbname)
    try:
        command.upgrade(alembic_config(v3_url), "head")
        yield v3_url
    finally:
        drop_database(admin_dsn, v3_dbname)


@pytest.fixture(scope="module")
def loaded_corpus_v3(corpus_v3_database_url: str, corpus_v3_dir: Path) -> str:
    result = load_corpus(corpus_v3_database_url, corpus_v3_dir, force=True)
    assert result.status == "loaded"
    return corpus_v3_database_url


@pytest.fixture(scope="module")
def corpus_v3_client(loaded_corpus_v3: str, corpus_v3_dir: Path) -> Iterator[TestClient]:
    app = create_app(settings=_v3_settings(loaded_corpus_v3, corpus_v3_dir))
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


def test_rollback_to_v2_rebuilds_search_without_qcvn(loaded_corpus_v3: str, corpus_v3_dir: Path) -> None:
    try:
        result = load_corpus(loaded_corpus_v3, DEFAULT_CORPUS_DIR, force=True)
        assert result.dataset_version == "2.0"
        app = create_app(settings=_v3_settings(loaded_corpus_v3, DEFAULT_CORPUS_DIR))
        with TestClient(app) as client:
            hits = client.get("/api/documents/search", params={"q": "mũ bảo hiểm"}).json()
            assert any(hit["doc_id"] == "168/2024/NĐ-CP" for hit in hits)
        with psycopg.connect(loaded_corpus_v3) as conn:
            assert conn.execute("SELECT count(*) FROM chunks WHERE kind LIKE 'qcvn_%'").fetchone() == (0,)
    finally:
        load_corpus(loaded_corpus_v3, corpus_v3_dir, force=True)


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


@pytest.mark.parametrize(
    ("suffix", "correct", "wrong", "number"),
    [
        ("M.3.R.412m", "Biển R.412m", "Chiều dài 412 m", "412"),
        ("M.4.I.448-300m", "Biển I.448", "Chiều dài 300 m", "300"),
        ("2257", "Biển R.413m", "Chiều dài 413 m", "413"),
        ("2518", "Biển I.444m", "Chiều dài 444 m", "444"),
        ("1606", "Ống thép Ø40", "Ống thép Ø999", "999"),
        ("P.3.IE.452~1", "Đường kính Ø100", "Đường kính Ø999", "999"),
        ("2866", "L = V²W/155", "L = V²W/999", "999"),
        ("1647", "Vận tốc 1,2 mét/s", "Vận tốc 1,3 m/s", "1,3"),
    ],
)
def test_real_qcvn_quantities(loaded_corpus_v3: str, suffix: str, correct: str, wrong: str, number: str) -> None:
    async def check() -> None:
        async with create_pool(loaded_corpus_v3) as pool:
            result = await LegalStructureStep(pool).run([f"{QCVN_DOC_ID}:QCVN41:{suffix}"])
        assert check_citations(f"{correct} [1].", result.chunks).status == "answer"
        mismatch = check_citations(f"{wrong} [1].", result.chunks)
        assert [(e.kind, e.text) for e in mismatch.soft_errors] == [("con_so_khong_khop", number)]

    asyncio.run(check())


def test_visual_page_number_cannot_support_geometry(loaded_corpus_v3: str) -> None:
    async def check() -> None:
        async with create_pool(loaded_corpus_v3) as pool:
            result = await LegalStructureStep(pool).run([f"{QCVN_DOC_ID}:QCVN41:M.1.P.107a"])
        assert "trang PDF 47" in result.chunks[0].noi_dung
        assert check_citations("Xem trang PDF 47 [1].", result.chunks).status == "answer"
        assert check_citations("Tọa độ là 47 [1].", result.chunks).status == "answer_warning"
        messages = build_generator_messages("Kích thước biển?", result.chunks)
        assert "visual_only" in messages[0].content
        assert "visual_only" not in result.chunks[0].to_wire_dict()

    asyncio.run(check())


def test_corpus_v3_mcp_search_and_lookup_scope(loaded_corpus_v3: str, corpus_v3_dir: Path) -> None:
    app = make_mcp_app(
        loaded_corpus_v3,
        auth_mode="none",
        embedding_client=FakeEmbeddingClient(),
        corpus_dir=corpus_v3_dir,
        bootstrap_super_admin_email="",
        bootstrap_super_admin_password="",
    )
    with sync_mcp_client(app) as client:
        search_result = call_tool_sync(client, "search_traffic_law", {"query": QCVN_SEARCH_QUERY, "limit": 10})
        assert search_result["isError"] is False, text_content(search_result)
        evidence = structured(search_result)["evidence"]
        item = next((entry for entry in evidence if entry["chunk_id"] == QCVN_SEARCH_CHUNK_ID), None)
        assert item is not None, [entry["chunk_id"] for entry in evidence]
        assert item["doc_id"] == QCVN_DOC_ID
        assert item["so_hieu"] == QCVN_DOC_ID
        assert item["dia_chi"] == QCVN_SEARCH_DIA_CHI
        assert item["loai_van_ban"] == "Thông tư"
        assert (item["dieu"], item["khoan"], item["diem"]) == (None, None, None)
        assert item["trang_thai"] == "in-force"
        assert item["hieu_luc"] == "con_hieu_luc"
        assert "P.107a" in item["noi_dung"]

        visual = next(entry for entry in evidence if entry["chunk_id"].endswith(":M.1.P.107a"))
        assert "visual_only" in visual["ghi_chu"]
        assert "visual_only" not in item["ghi_chu"]

        lookup_result = call_tool_sync(client, "lookup_legal_address", {"address": item["dia_chi"]})
        tree_result = call_tool_sync(
            client, "lookup_legal_address", {"address": "168/2024/NĐ-CP Điều 7 Khoản 2 Điểm h"}
        )

    assert lookup_result["isError"] is False, text_content(lookup_result)
    lookup = structured(lookup_result)
    assert lookup["status"] == "not_found"
    assert lookup["ly_do"] == "dia_chi_thieu_dieu"
    assert lookup["doc_id"] == QCVN_DOC_ID
    assert lookup["so_hieu"] == QCVN_DOC_ID
    assert lookup["doan_trich"] == []

    assert tree_result["isError"] is False, text_content(tree_result)
    assert structured(tree_result)["status"] == "found"


def test_corpus_v3_rag_evidence_includes_qcvn_chunk(loaded_corpus_v3: str, corpus_v3_dir: Path) -> None:
    app = create_app(
        settings=_v3_settings(loaded_corpus_v3, corpus_v3_dir),
        embedding_client=FakeEmbeddingClient(),
        decision_client=FakeDecisionClient(),
        llm_client=FakeLLMClient(),
    )
    client = TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"})
    with client:
        response = client.post("/api/chat", json={"question": QCVN_SEARCH_QUERY, "history": []})
    assert response.status_code == 200, response.text
    events = _parse_sse(response.text)
    evidence_frames = [data for event, data in events if event == "evidence"]
    assert evidence_frames, response.text
    chunks = evidence_frames[0]["chunks"]
    item = next((chunk for chunk in chunks if chunk["chunk_id"] == QCVN_SEARCH_CHUNK_ID), None)
    assert item is not None, [chunk["chunk_id"] for chunk in chunks]
    assert item["doc_id"] == QCVN_DOC_ID
    assert item["so_hieu"] == QCVN_DOC_ID
    assert item["dia_chi"] == QCVN_SEARCH_DIA_CHI
    assert item["loai_van_ban"] == "Thông tư"
    assert item["hieu_luc"] == "con_hieu_luc"
    assert "P.107a" in item["noi_dung"]


def _parse_sse(text: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data = line.removeprefix("data: ")
        events.append((event, json.loads(data)))
    return events
