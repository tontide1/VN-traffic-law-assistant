"""Cổng tương đương `-m model_gate`: ONNX thật vs `corpus_v2/embeddings/chunks.npy` (ADR-0001).

Thiếu artifact hoặc corpus là fail, không skip: cổng này chặn phát hành.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from embedding_service.config import Settings
from embedding_service.encoder import OnnxEncoder
from embedding_service.model_store import load_model_files

from .support import CORPUS_DIR, real_model_dir

pytestmark = pytest.mark.model_gate

GATE = 0.995
SAMPLE_PER_STRATUM = 110
EXPECTED_ROWS = 3190


def _load_chunks() -> list[dict]:
    path = CORPUS_DIR / "data/chunks.jsonl"
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def _row_index() -> dict[str, int]:
    path = CORPUS_DIR / "embeddings/chunks.jsonl"
    with path.open(encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh]
    return {row["chunk_id"]: index for index, row in enumerate(rows)}


def _stratum(n_tokens: int) -> str:
    if n_tokens <= 128:
        return "short"
    return "medium" if n_tokens <= 384 else "long"


def _stratified_sample(chunks: list[dict], row_index: dict[str, int]) -> list[tuple[dict, int]]:
    rng = np.random.default_rng(0)
    strata: dict[str, list[dict]] = {"short": [], "medium": [], "long": []}
    for chunk in chunks:
        strata[_stratum(chunk["n_tokens"])].append(chunk)
    picked: list[tuple[dict, int]] = []
    for rows in strata.values():
        take = min(SAMPLE_PER_STRATUM, len(rows))
        for position in sorted(rng.choice(len(rows), size=take, replace=False).tolist()):
            chunk = rows[position]
            picked.append((chunk, row_index[chunk["chunk_id"]]))
    return picked


def test_onnx_encoder_matches_corpus_vectors() -> None:
    model_dir = real_model_dir()
    settings = Settings(embedding_model_dir=str(model_dir))
    encoder = OnnxEncoder.from_files(load_model_files(settings), settings)
    encoder.warmup()

    chunks = _load_chunks()
    row_index = _row_index()
    reference = np.load(CORPUS_DIR / "embeddings/chunks.npy")
    assert reference.shape == (EXPECTED_ROWS, 1024), reference.shape
    assert len(row_index) == EXPECTED_ROWS, "embeddings/chunks.jsonl phải phủ đủ số hàng vector"

    sample = _stratified_sample(chunks, row_index)
    assert len(sample) >= 300, f"cần >= 300 chunk phân tầng, nhận {len(sample)}"

    batch = encoder.encode([chunk["text"] for chunk, _ in sample])
    vectors = batch.vectors
    ref_rows = reference[[row for _, row in sample]]
    assert vectors.shape == ref_rows.shape == (len(sample), 1024)

    cos = np.einsum("ij,ij->i", vectors, ref_rows)
    report = {
        "model_dir": str(model_dir),
        "chunks": len(sample),
        "min": round(float(cos.min()), 6),
        "p01": round(float(np.percentile(cos, 1)), 6),
        "mean": round(float(cos.mean()), 6),
        "below_gate": int((cos < GATE).sum()),
        "norms_min": round(float(np.linalg.norm(vectors, axis=1).min()), 6),
        "norms_max": round(float(np.linalg.norm(vectors, axis=1).max()), 6),
    }
    for name in ("short", "medium", "long"):
        mask = np.array([_stratum(chunk["n_tokens"]) == name for chunk, _ in sample])
        if mask.any():
            report[name] = {
                "n": int(mask.sum()),
                "min": round(float(cos[mask].min()), 6),
                "p01": round(float(np.percentile(cos[mask], 1)), 6),
            }
    print(json.dumps(report, ensure_ascii=False, indent=2))

    assert report["norms_min"] >= 0.999 and report["norms_max"] <= 1.001, report
    assert cos.min() >= GATE, f"min cosine {cos.min():.6f} < {GATE} — sai pooling/chuẩn hoá/truncation: {report}"
    assert np.percentile(cos, 1) >= GATE, f"p01 cosine {np.percentile(cos, 1):.6f} < {GATE}: {report}"
