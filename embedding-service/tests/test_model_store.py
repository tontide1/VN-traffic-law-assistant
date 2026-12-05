"""Ghép artifact theo `EMBEDDING_MODEL_DIR` (phẳng hoặc `onnx/`) và từ chối SHA-256 lệch."""

from __future__ import annotations

from pathlib import Path

import pytest

from embedding_service.config import Settings
from embedding_service.model_store import (
    PINNED_SHA256,
    ModelFilesMissingError,
    ModelIntegrityError,
    ModelStoreError,
    load_model_files,
    resolve_model_files,
)

from .support import write_dummy_model_dir


@pytest.mark.parametrize("subdir", ["", "onnx"])
def test_resolve_model_files_accepts_flat_and_onnx_layout(tmp_path: Path, subdir: str) -> None:
    root = write_dummy_model_dir(tmp_path / "model" / subdir if subdir else tmp_path / "model")

    files = resolve_model_files(Settings(embedding_model_dir=str(root)))

    assert (files.model.name, files.external_data.name, files.tokenizer.name) == (
        "model.onnx",
        "model.onnx_data",
        "tokenizer.json",
    )
    assert files.model.parent == root


def test_resolve_model_files_reports_missing_artifact(tmp_path: Path) -> None:
    root = write_dummy_model_dir(tmp_path / "model")
    (root / "model.onnx_data").unlink()

    with pytest.raises(ModelFilesMissingError, match="fetch-model"):
        resolve_model_files(Settings(embedding_model_dir=str(root)))


def test_resolve_model_files_rejects_other_model_id(tmp_path: Path) -> None:
    root = write_dummy_model_dir(tmp_path / "model")

    with pytest.raises(ModelStoreError, match="không khớp model đã ghim"):
        resolve_model_files(Settings(embedding_model_dir=str(root), embedding_model="khac/model"))


def test_load_model_files_rejects_wrong_checksum(tmp_path: Path) -> None:
    root = write_dummy_model_dir(tmp_path / "model")

    with pytest.raises(ModelIntegrityError) as excinfo:
        load_model_files(Settings(embedding_model_dir=str(root)))

    message = str(excinfo.value)
    assert "SHA-256" in message
    assert PINNED_SHA256["tokenizer.json"] in message
    assert "tokenizer.json" in message
