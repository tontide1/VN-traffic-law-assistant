"""Golden Set P7: bộ đã ghim hợp lệ và bộ kiểm nhãn bắt được lỗi thật."""

from __future__ import annotations

import pytest
from eval.schema import LEGAL_AS_OF, GoldenCase, GoldenSetError, load_golden_set, parse_case
from eval.validate_golden import CorpusFacts, check_labels

EMPTY_FACTS = CorpusFacts(
    chunk_status={"doc:Điều1": "con_hieu_luc"},
    provision_ids=frozenset({"doc:Điều1"}),
    stub_chunk_ids=frozenset(),
    amendment_sources={},
    metadata_docs={},
)


def payload(**expected: object) -> dict[str, object]:
    base: dict[str, object] = {
        "status": "answer",
        "abstain": False,
        "evidence": "chunks",
        "answer_points": ["một ý bắt buộc"],
        "gold_chunk_ids": ["doc:Điều1"],
        "gold_provision_ids": ["doc:Điều1"],
    }
    base.update(expected)
    return {
        "id": "CASE-1",
        "group": "muc_phat",
        "turns": ["câu hỏi?"],
        "expected": base,
        "legal_as_of": LEGAL_AS_OF,
    }


def one(payload_dict: dict[str, object]) -> GoldenCase:
    return parse_case(payload_dict)


def test_committed_golden_set_is_valid() -> None:
    cases = load_golden_set()
    assert len(cases) >= 100
    assert {case.group for case in cases} == {
        "so_hieu_vbhn",
        "muc_phat",
        "nhieu_luot",
        "ood",
        "bay_bai_bo",
        "bay_sua_doi",
        "hieu_luc",
        "quy_dinh_chung",
    }
    assert any(len(case.turns) >= 2 for case in cases)
    assert any(case.expected.evidence == "metadata_only" for case in cases)
    assert any(case.expected.allows_repealed_citation for case in cases)
    assert any(case.amendment_scope_reviewed for case in cases)
    # Nhãn phải trỏ đúng định danh corpus dạng `<doc_id>:<địa chỉ>`, không phải output chatbot.
    for case in cases:
        for chunk_id in case.expected.gold_chunk_ids:
            doc_id, _, address = chunk_id.partition(":")
            assert doc_id and address, chunk_id


def test_abstain_case_cannot_carry_labels() -> None:
    with pytest.raises(GoldenSetError, match="abstain"):
        parse_case(
            {
                "id": "CASE-2",
                "group": "ood",
                "turns": ["thời tiết hôm nay?"],
                "legal_as_of": LEGAL_AS_OF,
                "expected": {
                    "status": "refusal",
                    "abstain": True,
                    "evidence": "chunks",
                    "answer_points": ["không"],
                },
            }
        )


def test_metadata_only_case_must_find_non_loaded_document() -> None:
    case = one(
        payload(
            evidence="metadata_only",
            gold_chunk_ids=[],
            gold_provision_ids=[],
            answer_points=["đã bị bãi bỏ"],
        )
    )
    case = GoldenCase(
        id=case.id,
        group=case.group,
        turns=("Nghị định 160/2024/NĐ-CP còn hiệu lực không?",),
        expected=case.expected,
    )
    missing = check_labels([case], EMPTY_FACTS)
    assert any("không có trong corpus" in error for error in missing.errors)

    loaded = CorpusFacts(
        chunk_status={},
        provision_ids=frozenset(),
        stub_chunk_ids=frozenset(),
        amendment_sources={},
        metadata_docs={"160/2024/NĐ-CP": ("repealed", True)},
    )
    assert any("`loaded`" in error for error in check_labels([case], loaded).errors)

    fine = CorpusFacts(
        chunk_status={},
        provision_ids=frozenset(),
        stub_chunk_ids=frozenset(),
        amendment_sources={},
        metadata_docs={"160/2024/NĐ-CP": ("repealed", False)},
    )
    assert check_labels([case], fine).ok


def test_repealed_lookup_requires_stub_gold_chunk() -> None:
    case = one(payload(allows_repealed_citation=True))
    facts = CorpusFacts(
        chunk_status={"doc:Điều1": "con_hieu_luc"},
        provision_ids=frozenset({"doc:Điều1"}),
        stub_chunk_ids=frozenset(),
        amendment_sources={},
        metadata_docs={},
    )
    assert any("repeal_spans" in error for error in check_labels([case], facts).errors)

    without_permission = one(payload())
    stub_facts = CorpusFacts(
        chunk_status={"doc:Điều1": "con_hieu_luc"},
        provision_ids=frozenset({"doc:Điều1"}),
        stub_chunk_ids=frozenset({"doc:Điều1"}),
        amendment_sources={},
        metadata_docs={},
    )
    assert any("allows_repealed_citation" in error for error in check_labels([without_permission], stub_facts).errors)
    assert check_labels([case], stub_facts).ok


def test_missing_chunk_and_provision_are_errors() -> None:
    report = check_labels([one(payload(gold_chunk_ids=["doc:Điều9"], gold_provision_ids=["doc:Điều9"]))], EMPTY_FACTS)
    assert any("chunk không có trong corpus: doc:Điều9" in error for error in report.errors)
    assert any("provision không có trong corpus: doc:Điều9" in error for error in report.errors)


def test_amended_gold_chunk_without_source_amendment_warns() -> None:
    facts = CorpusFacts(
        chunk_status={"doc:Điều1": "bi_sua_doi"},
        provision_ids=frozenset({"doc:Điều1"}),
        stub_chunk_ids=frozenset(),
        amendment_sources={"doc:Điều1": frozenset({"amend:Điều19"})},
        metadata_docs={},
    )
    report = check_labels([one(payload())], facts)
    assert report.ok
    assert any("needs_human_review" in warning for warning in report.warnings)

    reviewed = dict(payload(), amendment_scope_reviewed=True)
    assert check_labels([one(reviewed)], facts).warnings == ()


def test_gold_chunk_covering_amendment_source_is_not_warned() -> None:
    facts = CorpusFacts(
        chunk_status={"doc:Điều1": "bi_sua_doi"},
        provision_ids=frozenset({"doc:Điều1", "amend:Điều2"}),
        stub_chunk_ids=frozenset(),
        amendment_sources={"doc:Điều1": frozenset({"amend:Điều2.Khoản2"})},
        metadata_docs={},
    )
    covering = payload(gold_chunk_ids=["doc:Điều1", "amend:Điều2"], gold_provision_ids=["amend:Điều2"])
    assert check_labels([one(covering)], facts).warnings == ()

    covered = one(payload(gold_chunk_ids=["doc:Điều1", "amend:Điều19"], gold_provision_ids=["doc:Điều1"]))
    covered_facts = CorpusFacts(
        chunk_status={"doc:Điều1": "bi_sua_doi", "amend:Điều19": "con_hieu_luc"},
        provision_ids=frozenset({"doc:Điều1"}),
        stub_chunk_ids=frozenset(),
        amendment_sources={"doc:Điều1": frozenset({"amend:Điều19"})},
        metadata_docs={},
    )
    assert check_labels([covered], covered_facts).warnings == ()
