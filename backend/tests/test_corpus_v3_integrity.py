"""Khóa hồi quy các guard inventory/nội dung QCVN 41 của `_verify_v3_qcvn41` (F05, ADR-0014)."""

from __future__ import annotations

import pytest

from traffic_law_chatbot.corpus.integrity import (
    QCVN_DOC_ID,
    CorpusDataset,
    CorpusIntegrityError,
    _verify_v3_qcvn41,
)

SPLIT_TEXT_IDS = (f"{QCVN_DOC_ID}:QCVN41:3760", f"{QCVN_DOC_ID}:QCVN41:4050")


def _verify(
    dataset: CorpusDataset,
    *,
    meta_changes: dict[str, object] | None = None,
    chunks: list[dict] | None = None,
) -> None:
    dataset_json = dataset.dataset
    if meta_changes:
        dataset_json = {
            **dataset_json,
            "qcvn41": {**dataset_json["qcvn41"], **meta_changes},
        }
    _verify_v3_qcvn41(
        dataset_json,
        dataset.root,
        dataset.documents,
        list(dataset.chunks) if chunks is None else chunks,
    )


def _mutate_chunk(dataset: CorpusDataset, target_id: str, **changes: object) -> list[dict]:
    return [{**chunk, **changes} if chunk["chunk_id"] == target_id else chunk for chunk in dataset.chunks]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("part5_source", "sources/other.pdf"),
        ("part5_sha256", "0" * 64),
        ("base_corpus_manifest_sha256", "0" * 64),
    ],
)
def test_verify_v3_pins_part5_and_base_manifest_metadata(
    dataset_v3: CorpusDataset,
    field: str,
    value: str,
) -> None:
    with pytest.raises(CorpusIntegrityError, match=field):
        _verify(dataset_v3, meta_changes={field: value})


def test_verify_v3_pins_measured_max_tokens_metadata(dataset_v3: CorpusDataset) -> None:
    qcvn_chunks = [
        chunk
        for chunk in dataset_v3.chunks
        if chunk["doc_id"] == QCVN_DOC_ID and str(chunk["kind"]).startswith("qcvn_")
    ]
    measured_max = max(chunk["n_tokens"] for chunk in qcvn_chunks)
    with pytest.raises(CorpusIntegrityError, match="max_tokens"):
        _verify(dataset_v3, meta_changes={"max_tokens": measured_max + 1})


def test_verify_v3_pins_471_text_items(dataset_v3: CorpusDataset) -> None:
    plain_text = [
        chunk
        for chunk in dataset_v3.chunks
        if chunk["doc_id"] == QCVN_DOC_ID and chunk["kind"] == "qcvn_text" and "~" not in chunk["chunk_id"]
    ]
    first, second = plain_text[0], plain_text[1]
    chunks = _mutate_chunk(dataset_v3, first["chunk_id"], provision_id=second["provision_id"])
    with pytest.raises(CorpusIntegrityError, match="471"):
        _verify(dataset_v3, chunks=chunks)


@pytest.mark.parametrize("split_id", SPLIT_TEXT_IDS)
def test_verify_v3_requires_k_text_split_minimum_two_parts(
    dataset_v3: CorpusDataset,
    split_id: str,
) -> None:
    other_text = next(
        chunk
        for chunk in dataset_v3.chunks
        if chunk["doc_id"] == QCVN_DOC_ID and chunk["kind"] == "qcvn_text" and "~" not in chunk["chunk_id"]
    )
    chunks = _mutate_chunk(
        dataset_v3,
        f"{split_id}~2",
        provision_id=other_text["provision_id"],
        part=None,
    )
    with pytest.raises(CorpusIntegrityError, match="phải được tách"):
        _verify(dataset_v3, chunks=chunks)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"chunk_id": f"{SPLIT_TEXT_IDS[0]}~3"}, "tuần tự"),
        ({"part": None}, "part='split'"),
        ({"n_tokens": 513}, "≤ 512"),
    ],
)
def test_verify_v3_enforces_k_split_shape_and_limit(
    dataset_v3: CorpusDataset,
    changes: dict[str, object],
    match: str,
) -> None:
    target_id = f"{SPLIT_TEXT_IDS[0]}~2"
    chunks = _mutate_chunk(dataset_v3, target_id, **changes)
    with pytest.raises(CorpusIntegrityError, match=match):
        _verify(dataset_v3, chunks=chunks)


def test_verify_v3_pins_350_visual_only_ids_by_digest(dataset_v3: CorpusDataset) -> None:
    victim = next(chunk for chunk in dataset_v3.chunks if chunk["kind"] == "qcvn_visual")
    chunks = _mutate_chunk(
        dataset_v3,
        victim["chunk_id"],
        provision_id=f"{QCVN_DOC_ID}:QCVN41:M.9.bogus",
    )
    with pytest.raises(CorpusIntegrityError, match="tập ID visual_only"):
        _verify(dataset_v3, chunks=chunks)


def test_verify_v3_requires_one_chunk_per_visual_only_item(dataset_v3: CorpusDataset) -> None:
    victim = next(chunk for chunk in dataset_v3.chunks if chunk["kind"] == "qcvn_visual")
    meta = dataset_v3.dataset["qcvn41"]
    chunks = [
        *dataset_v3.chunks,
        {**victim, "chunk_id": f"{victim['chunk_id']}~dup"},
    ]
    meta_changes = {
        "chunks_total": meta["chunks_total"] + 1,
        "chunks_visual_only": meta["chunks_visual_only"] + 1,
    }
    with pytest.raises(CorpusIntegrityError, match="đúng 1 chunk"):
        _verify(dataset_v3, meta_changes=meta_changes, chunks=chunks)


def test_verify_v3_pins_visual_only_content_by_digest(dataset_v3: CorpusDataset) -> None:
    victim = next(chunk for chunk in dataset_v3.chunks if chunk["provision_id"] == f"{QCVN_DOC_ID}:QCVN41:Bang:O")
    body = f"{victim['body']}\n- Rộng tổng: 4130"
    chunks = _mutate_chunk(
        dataset_v3,
        victim["chunk_id"],
        body=body,
        text=f"{victim['header']}\n{body}",
    )
    with pytest.raises(CorpusIntegrityError, match="băm nội dung visual_only"):
        _verify(dataset_v3, chunks=chunks)


def test_verify_v3_rejects_dimensions_in_visual_footnotes(dataset_v3: CorpusDataset) -> None:
    victim = next(c for c in dataset_v3.chunks if c["provision_id"].endswith(":M.4.I.440"))
    notes = [*victim["footnotes"], {"anchor": "ghi_chu_hinh", "text": "56.25 mm"}]
    with pytest.raises(CorpusIntegrityError, match="băm nội dung visual_only"):
        _verify(dataset_v3, chunks=_mutate_chunk(dataset_v3, victim["chunk_id"], footnotes=notes))


def test_verify_v3_rejects_text_header_body_mismatch(dataset_v3: CorpusDataset) -> None:
    victim = next(chunk for chunk in dataset_v3.chunks if chunk["kind"] == "qcvn_visual")
    chunks = _mutate_chunk(dataset_v3, victim["chunk_id"], text=f"{victim['text']} ")
    with pytest.raises(CorpusIntegrityError, match="text lệch header/body"):
        _verify(dataset_v3, chunks=chunks)
