"""Hỗ trợ test: session/tokenizer giả và phân giải thư mục model thật cho cổng `model_gate`."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from embedding_service.encoder import EmbeddingBatch
from embedding_service.model_store import MODEL_REVISION

TINY_DIM = 4
# Giá trị CLS cố định để phân biệt CLS pooling với mean pooling.
CLS_ROW = np.arange(1, TINY_DIM + 1, dtype=np.float32)
REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO_ROOT / "corpus_v2"


class RecordingSession:
    """Session giả: ghi lại feed và trả `token_embeddings` có hàng 0 cố định."""

    def __init__(self, dim: int = TINY_DIM) -> None:
        self.dim = dim
        self.feeds: list[dict[str, np.ndarray]] = []

    def run(self, output_names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.feeds.append(feeds)
        batch, seq = feeds["input_ids"].shape
        hidden = np.ones((batch, seq, self.dim), dtype=np.float32)
        hidden[:, 0, :] = CLS_ROW
        return [hidden]


class FakeEncoder:
    """Encoder giả cho test HTTP: không nạp model, vector xác định theo nội dung."""

    def __init__(self, dim: int = TINY_DIM) -> None:
        self.dim = dim
        self.warmup_calls = 0
        self.seen: list[list[str]] = []

    def warmup(self) -> None:
        self.warmup_calls += 1

    def encode(self, texts: list[str] | tuple[str, ...]) -> EmbeddingBatch:
        texts = list(texts)
        self.seen.append(texts)
        vectors = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            vectors[row, 0] = float(len(text))
        return EmbeddingBatch(vectors=vectors, token_counts=[len(text.split()) for text in texts])

    async def aencode(self, texts: list[str] | tuple[str, ...]) -> EmbeddingBatch:
        return self.encode(texts)


def write_dummy_model_dir(directory: Path) -> Path:
    """Ghi 3 tệp rỗng đúng tên artifact (dùng cho test phân giải đường dẫn)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("model.onnx", "model.onnx_data", "tokenizer.json"):
        (directory / name).write_bytes(b"")
    return directory


def real_model_dir() -> Path:
    """Thư mục artifact ONNX thật cho cổng `model_gate` (thiếu thì test phải fail, không skip)."""
    candidates: list[Path] = []
    if env_dir := os.environ.get("EMBEDDING_MODEL_DIR"):
        # Env đặt tường minh là nguồn duy nhất: sai đường dẫn thì fail ngay, không rơi về fallback dev.
        candidates.append(Path(env_dir).expanduser())
    else:
        candidates.append(
            Path.home() / ".cache/huggingface/hub/models--AITeamVN--Vietnamese_Embedding/snapshots" / MODEL_REVISION
        )
        # Bản copy phẳng của Spike S-01 (gitignored) — đường dẫn dev sẵn có trên máy này.
        candidates.append(REPO_ROOT / ".scratch/s01-onnx-spike/model")
    for candidate in candidates:
        for directory in (candidate, candidate / "onnx"):
            if (directory / "model.onnx").is_file() and (directory / "tokenizer.json").is_file():
                return directory
    raise FileNotFoundError(
        "cổng model_gate cần artifact ONNX thật: đặt EMBEDDING_MODEL_DIR hoặc chạy "
        f"`uv run fetch-model --dest <dir>` (revision {MODEL_REVISION}). Đã thử: {[str(c) for c in candidates]}"
    )
