"""Bảng tra cứu ADR-0007 tính từ `corpus_v2` (P2-03): alias, sửa đổi 3 cấp, bãi bỏ, hiệu lực."""

from __future__ import annotations

import tomllib
from collections import Counter

import pytest

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import CorpusDataset, load_dataset
from traffic_law_chatbot.corpus.lookups import (
    build_amendment_links,
    build_doc_aliases,
    build_future_effectivity,
    build_repeal_spans,
    is_stub_chunk,
)
from traffic_law_chatbot.retrieval.text import fold_vietnamese


@pytest.fixture(scope="module")
def dataset() -> CorpusDataset:
    return load_dataset(Settings().resolved_corpus_dir())


def _links(dataset: CorpusDataset):
    return build_amendment_links(dataset.provisions, dataset.documents, dataset.chunks)


def test_via_edges_split_into_consolidated_and_three_level_active(dataset: CorpusDataset) -> None:
    links = _links(dataset)
    consolidated = [row for row in links if row.link_kind == "consolidated"]
    active = [row for row in links if row.link_kind == "active"]

    assert len({(row.chunk_id, row.source_id) for row in consolidated}) == 287
    assert all(row.resolved_chunk_id is None and row.resolution == "none" for row in consolidated)

    edges = Counter(row.resolution for row in active)
    assert len({(row.chunk_id, row.source_id) for row in active}) == 253
    assert sum(edges.values()) == len(active)
    assert all(row.resolved_chunk_id for row in active)
    # 33 cạnh đa đích (`236/2026/NĐ-CP:Điều13~n`) sinh thêm dòng, nên tổng dòng active > 253.
    assert len(active) == 368
    multi_target = Counter((row.chunk_id, row.source_id) for row in active)
    assert sum(1 for count in multi_target.values() if count > 1) == 33


def test_active_edges_resolve_exact_parent_children(dataset: CorpusDataset) -> None:
    index_resolutions: dict[tuple[str, str], str] = {
        (row.chunk_id, row.source_id): row.resolution
        for row in _links(dataset)
        if row.link_kind == "active"
    }
    assert Counter(index_resolutions.values()) == {"exact": 168, "parent": 66, "children": 19}


def test_repeal_spans_cover_stub_phrase_and_repealed_payload(dataset: CorpusDataset) -> None:
    spans = build_repeal_spans(dataset.chunks)
    assert Counter(row.kind for row in spans) == {"stub": 14, "phrase": 6, "provision": 12}

    chunks = {chunk["chunk_id"]: chunk for chunk in dataset.chunks}
    stub_ids = {row.chunk_id for row in spans if row.kind == "stub"}
    assert {
        "49/VBHN-VPQH@2026-03-17:Điều83",
        "58/VBHN-BXD@2026-07-02#p1:Điều68",
        "58/VBHN-BXD@2026-07-02#p1:Điều72",
        "55/VBHN-VPQH@2026-03-23:Điều62.Khoản7",
    } <= stub_ids
    # 11 Điều ngắn có toàn bộ nội dung nằm trong `header` (`body == ""`) vẫn đang hiệu lực.
    assert "36/2024/TT-BYT:Điều6" not in stub_ids
    assert "47/2024/TT-BGTVT:Điều14" not in stub_ids
    assert all(is_stub_chunk(chunks[chunk_id]["header"], chunks[chunk_id]["body"]) for chunk_id in stub_ids)

    for row in spans:
        if row.kind == "phrase":
            body = chunks[row.chunk_id]["body"]
            assert body[row.start : row.end] == row.span
        if row.kind == "provision":
            payload_text = next(
                provision["text"] for provision in dataset.provisions if provision["id"] == row.provision_id
            )
            assert "bãi bỏ" not in chunks[row.chunk_id]["text"].lower()
            assert payload_text.strip() not in chunks[row.chunk_id]["text"]


def test_future_effectivity_attaches_to_effectivity_and_content_chunks(dataset: CorpusDataset) -> None:
    rows = build_future_effectivity(
        dataset.provenance_dir, dataset.provisions, dataset.relations, dataset.chunks
    )
    declared = tomllib.loads((dataset.provenance_dir / "effectivity_future.toml").read_text(encoding="utf-8"))[
        "rows"
    ]
    declared_ids = {entry["provision_id"] for entry in declared}
    assert {row.provision_id for row in rows} == declared_ids

    effectivity = [row for row in rows if row.applies_to == "effectivity"]
    assert {row.provision_id for row in effectivity} == declared_ids
    assert all(row.effective_from.year >= 2027 for row in effectivity)
    # Provision nêu mốc hiệu lực không có chunk riêng thì gắn lên chunk Điều chứa nó.
    assert any(row.provision_id == "236/2026/NĐ-CP:Điều18.Khoản2" for row in effectivity)

    override = {row.chunk_id for row in rows if row.provision_id == "238/2026/NĐ-CP:Điều18.Khoản4"}
    assert "238/2026/NĐ-CP:Điều7.Khoản1.Điểmd" in override
    assert "168/2024/NĐ-CP:Điều20.Khoản5.Điểma" in override
    assert "168/2024/NĐ-CP:Điều26.Khoản7.Điểmi" in override
    assert len({row.chunk_id for row in rows if row.applies_to == "content"}) >= 28


def test_doc_aliases_point_originals_at_indexed_consolidations(dataset: CorpusDataset) -> None:
    aliases = {(row.alias, row.doc_id): row.kind for row in build_doc_aliases(dataset.documents)}

    # Văn bản gốc bị hợp nhất → VBHN đang index.
    assert aliases[("158/2024/nd-cp", "58/VBHN-BXD@2026-07-02")] == "part_of"
    assert aliases[("nd 158", "58/VBHN-BXD@2026-07-02")] == "part_of"
    assert aliases[("nghi dinh 158", "58/VBHN-BXD@2026-07-02")] == "part_of"
    assert aliases[("tt 79", "41/VBHN-BCA@2025-09-11")] == "part_of"
    assert aliases[("luat 36", "55/VBHN-VPQH@2026-03-23")] == "part_of"
    # VBHN index=false → chuyển alias sang các thông tư thành phần đang index.
    assert aliases[("14/vbhn-bca", "65/2024/TT-BCA")] == "consolidates"
    assert aliases[("14/vbhn-bca", "13/2025/TT-BCA")] == "consolidates"
    # Không chuyển ngược thông tư đang index sang VBHN index=false.
    assert ("79/2024/tt-bca", "14/VBHN-BCA@2025-04-26") not in aliases
    # Văn bản chỉ có metadata giữ alias chính chủ để tra cứu lịch sử.
    for doc_id in ("160/2024/NĐ-CP", "100/2019/NĐ-CP", "82/2024/TT-BCA"):
        assert (fold_vietnamese(doc_id), doc_id) in aliases
    # Cả 28 văn bản index=true đều có alias số hiệu trỏ tới chính nó.
    for document in (row for row in dataset.documents if row["index"]):
        assert (fold_vietnamese(document["number"]), document["doc_id"]) in aliases


def test_every_chunk_of_an_indexed_document_is_reachable_by_alias(dataset: CorpusDataset) -> None:
    aliased = {row.doc_id for row in build_doc_aliases(dataset.documents)}
    chunk_docs = {chunk["doc_id"] for chunk in dataset.chunks}
    assert chunk_docs <= aliased
