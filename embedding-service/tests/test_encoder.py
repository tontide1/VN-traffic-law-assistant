"""CLS pooling + L2, truncation 2048 và padding theo `<pad>` của tokenizer.json (ADR-0001)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from tokenizers import Tokenizer, models, pre_tokenizers

from embedding_service.encoder import MAX_SEQ_LENGTH, OnnxEncoder, build_tokenizer

from .support import CLS_ROW, TINY_DIM, RecordingSession


def _word_level_tokenizer() -> Tokenizer:
    tokenizer = Tokenizer(models.WordLevel({"<pad>": 0, "<unk>": 1}, unk_token="<unk>"))
    tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    return tokenizer


def _encoder(session: RecordingSession, *, batch_size: int = 8) -> OnnxEncoder:
    tokenizer = _word_level_tokenizer()
    tokenizer.enable_truncation(max_length=MAX_SEQ_LENGTH)
    tokenizer.enable_padding(pad_id=0, pad_token="<pad>")
    return OnnxEncoder(session, tokenizer, dim=TINY_DIM, batch_size=batch_size)


def test_encode_uses_cls_pooling_and_l2_norm(recording_session: RecordingSession) -> None:
    encoder = _encoder(recording_session)

    batch = encoder.encode(["điều kiện tham gia giao thông", "xe máy chuyên dùng"])

    expected = CLS_ROW / np.linalg.norm(CLS_ROW)
    assert batch.vectors.shape == (2, TINY_DIM)
    assert np.allclose(batch.vectors[0], expected), "vector phải là hàng CLS đã chuẩn hoá L2"
    assert np.allclose(batch.vectors[1], expected)
    assert np.allclose(np.linalg.norm(batch.vectors, axis=1), 1.0, atol=1e-6), "thiếu chuẩn hoá L2"
    mean_pooled = np.ones(TINY_DIM, dtype=np.float32)
    mean_pooled[0] = CLS_ROW[0]
    assert not np.allclose(batch.vectors[0], mean_pooled / np.linalg.norm(mean_pooled)), "không được mean pooling"


def test_encode_truncates_sequence_at_2048(recording_session: RecordingSession) -> None:
    encoder = _encoder(recording_session)

    batch = encoder.encode(["giao thông " * 3000])

    ids = recording_session.feeds[0]["input_ids"]
    assert ids.shape[1] == MAX_SEQ_LENGTH, f"chuỗi phải bị cắt còn {MAX_SEQ_LENGTH} token, nhận {ids.shape[1]}"
    assert recording_session.feeds[0]["attention_mask"].sum() == MAX_SEQ_LENGTH
    assert batch.token_counts == [MAX_SEQ_LENGTH]


def test_encode_micro_batches_and_pads_to_batch_max(recording_session: RecordingSession) -> None:
    encoder = _encoder(recording_session, batch_size=2)

    batch = encoder.encode(["một hai ba bốn", "năm", "sáu bảy"])

    shapes = [feed["input_ids"].shape for feed in recording_session.feeds]
    assert shapes == [(2, 4), (1, 2)], f"micro-batch 2 dòng, padding theo dòng dài nhất: {shapes}"
    assert batch.vectors.shape == (3, TINY_DIM)


def test_build_tokenizer_enforces_truncation_and_pad_token(tmp_path: Path) -> None:
    tokenizer = _word_level_tokenizer()
    tokenizer.add_special_tokens(["<pad>"])
    path = tmp_path / "tokenizer.json"
    path.write_text(tokenizer.to_str(), encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["padding"] is None, "artifact gốc không khai báo padding"

    built = build_tokenizer(path)

    assert built.truncation["max_length"] == MAX_SEQ_LENGTH
    assert built.padding["pad_token"] == "<pad>"
    assert built.padding["pad_id"] == 0


def test_build_tokenizer_requires_pad_token(tmp_path: Path) -> None:
    path = tmp_path / "tokenizer.json"
    path.write_text(Tokenizer(models.WordLevel({"<unk>": 0}, unk_token="<unk>")).to_str(), encoding="utf-8")

    with pytest.raises(ValueError, match="<pad>"):
        build_tokenizer(path)
