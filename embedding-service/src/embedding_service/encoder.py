"""ONNX Runtime CPU encoder: CLS pooling + chuẩn hoá L2 (ADR-0001)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anyio
import anyio.to_thread
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .config import Settings
from .model_store import ModelFiles

# Hằng số hợp đồng: đổi phải có ADR (ADR-0001).
EMBEDDING_DIM = 1024
MAX_SEQ_LENGTH = 2048
HIDDEN_OUTPUT = "token_embeddings"
WARMUP_TEXT = "Trật tự, an toàn giao thông đường bộ"

# Tinh chỉnh vận hành: micro-batch + trần suy luận đồng thời để không nghẽn CPU/healthz.
MICRO_BATCH_SIZE = 8
MAX_CONCURRENT_INFERENCES = 2


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: np.ndarray
    token_counts: list[int]


class Encoder(Protocol):
    dim: int

    def warmup(self) -> None: ...

    def encode(self, texts: Sequence[str]) -> EmbeddingBatch: ...

    async def aencode(self, texts: Sequence[str]) -> EmbeddingBatch: ...


def build_session(model_path: Path, *, intra_op_threads: int, inter_op_threads: int) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = intra_op_threads
    options.inter_op_num_threads = inter_op_threads
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # Chỉ CPU EP: wheel có thể kèm AzureExecutionProvider.
    return ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])


def _pad_token(tokenizer_path: Path) -> tuple[int, str]:
    config = json.loads(Path(tokenizer_path).read_text(encoding="utf-8"))
    for token in config.get("added_tokens", []):
        if token.get("content") == "<pad>":
            return int(token["id"]), "<pad>"
    raise ValueError(f"{tokenizer_path} không khai báo token <pad>")


def build_tokenizer(tokenizer_path: Path, *, max_seq_length: int = MAX_SEQ_LENGTH) -> Tokenizer:
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    # tokenizer.json không khai báo padding/truncation; `model_max_length=8192` trong
    # tokenizer_config.json bị bỏ qua, chốt tường minh 2048 theo ADR-0001.
    pad_id, pad_token = _pad_token(tokenizer_path)
    tokenizer.enable_truncation(max_length=max_seq_length)
    tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)
    return tokenizer


class OnnxEncoder:
    def __init__(
        self,
        session: ort.InferenceSession,
        tokenizer: Tokenizer,
        *,
        dim: int = EMBEDDING_DIM,
        batch_size: int = MICRO_BATCH_SIZE,
        max_concurrency: int = MAX_CONCURRENT_INFERENCES,
    ) -> None:
        self._session = session
        self._tokenizer = tokenizer
        self._batch_size = batch_size
        self._semaphore = anyio.Semaphore(max_concurrency)
        self.dim = dim

    @classmethod
    def from_files(cls, files: ModelFiles, settings: Settings | None = None) -> OnnxEncoder:
        settings = settings or Settings()
        session = build_session(
            files.model,
            intra_op_threads=settings.onnx_intra_op_threads,
            inter_op_threads=settings.onnx_inter_op_threads,
        )
        return cls(session, build_tokenizer(files.tokenizer))

    def warmup(self) -> None:
        self.encode([WARMUP_TEXT])

    def encode(self, texts: Sequence[str]) -> EmbeddingBatch:
        if not texts:
            return EmbeddingBatch(np.zeros((0, self.dim), dtype=np.float32), [])
        vectors = np.empty((len(texts), self.dim), dtype=np.float32)
        token_counts: list[int] = []
        for start in range(0, len(texts), self._batch_size):
            chunk = list(texts[start : start + self._batch_size])
            batch_vectors, batch_tokens = self._infer(chunk)
            vectors[start : start + len(chunk)] = batch_vectors
            token_counts.extend(batch_tokens)
        return EmbeddingBatch(vectors, token_counts)

    async def aencode(self, texts: Sequence[str]) -> EmbeddingBatch:
        # ONNX Runtime là lệnh gọi blocking: chạy trong threadpool để `/healthz` vẫn trả lời.
        async with self._semaphore:
            return await anyio.to_thread.run_sync(lambda: self.encode(texts))

    def _infer(self, texts: list[str]) -> tuple[np.ndarray, list[int]]:
        encodings = self._tokenizer.encode_batch(texts)
        input_ids = np.array([enc.ids for enc in encodings], dtype=np.int64)
        attention_mask = np.array([enc.attention_mask for enc in encodings], dtype=np.int64)
        hidden = self._session.run(
            [HIDDEN_OUTPUT],
            {"input_ids": input_ids, "attention_mask": attention_mask},
        )[0]
        # CLS pooling: hàng token đầu tiên của last_hidden_state.
        cls = np.asarray(hidden[:, 0, :], dtype=np.float32)
        norms = np.linalg.norm(cls, axis=1, keepdims=True)
        vectors = cls / np.maximum(norms, 1e-12)
        return vectors, [len(enc.ids) for enc in encodings]
