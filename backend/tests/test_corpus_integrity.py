"""Toàn vẹn `corpus_v2`: số đếm/vector khớp khai báo và phát hiện tệp bị sửa (P2-01)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import CorpusIntegrityError, load_dataset, verify_manifest


def test_corpus_v2_matches_manifest_and_declared_counts() -> None:
    # Hợp đồng P2-01: bộ nạp chỉ chấp nhận bundle khớp MANIFEST.sha256 + dataset.json.
    dataset = load_dataset(Settings().resolved_corpus_dir())

    assert dataset.dataset_version == "2.0"
    assert (len(dataset.documents), len(dataset.provisions), len(dataset.chunks), len(dataset.relations)) == (
        50,
        32040,
        3190,
        4947,
    )
    assert sum(1 for doc in dataset.documents if doc["index"]) == 28
    assert dataset.embeddings.shape == (3190, 1024)
    assert dataset.embeddings.dtype == "<f4"


def test_manifest_rejects_missing_or_tampered_file(tmp_path: Path) -> None:
    payload = b"corpus"
    (tmp_path / "data.jsonl").write_text(payload.decode(), encoding="utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    manifest = tmp_path / "MANIFEST.sha256"
    manifest.write_text(f"{digest}  data.jsonl\n", encoding="utf-8")
    assert verify_manifest(tmp_path) == hashlib.sha256(manifest.read_bytes()).hexdigest()

    (tmp_path / "data.jsonl").write_text("corpus-da-bi-sua", encoding="utf-8")
    with pytest.raises(CorpusIntegrityError, match="SHA-256 lệch"):
        verify_manifest(tmp_path)

    (tmp_path / "data.jsonl").unlink()
    with pytest.raises(CorpusIntegrityError, match="không tồn tại"):
        verify_manifest(tmp_path)
