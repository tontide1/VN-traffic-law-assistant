"""Bất biến `EvidencePolicy` cho nháp AI và duyệt/đính chính (Ticket 02, AC03/AC05)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from traffic_law_chatbot.copilot.evidence_policy import evaluate_approval, evaluate_draft
from traffic_law_chatbot.copilot.types import CaseContext, ConflictResolution, DraftOutput


@pytest.fixture(autouse=True)
def clean_app_tables() -> Iterator[None]:
    """Test thuần Python, không cần fixture DB của conftest."""
    yield


CHECK_DATE = date(2026, 12, 6)
DOC = "168/2024/NĐ-CP"
CASE_ID = 10


def _fact(
    *,
    scope: str = "document",
    ref: str | None = None,
    locator: str = "trang 1",
    effect: str = "unchanged",
    effective_on: str | None = None,
    history_through: str | None = "2026-12-06",
    doc_id: str = DOC,
    origin: str = "admin",
) -> dict:
    return {
        "target_doc_id": doc_id,
        "target_scope_level": scope,
        "target_provision_ref": ref,
        "locator": locator,
        "effect": effect,
        "effective_on": effective_on,
        "history_through": history_through,
        "origin": origin,
    }


def _evidence(
    evidence_id: int = 1,
    *,
    case_id: int = CASE_ID,
    kind: str = "effectivity_history",
    source_origin: str = "admin_manual",
    http_status: int | None = None,
    facts: list[dict] | None = None,
    excerpt_text: str | None = None,
    url: str | None = None,
) -> dict:
    return {
        "id": evidence_id,
        "case_id": case_id,
        "source_origin": source_origin,
        "evidence_kind": kind,
        "facts_json": facts if facts is not None else [],
        "http_status": http_status,
        "excerpt_text": excerpt_text,
        "url": url,
    }


def _case(**overrides) -> CaseContext:
    data = {
        "case_id": CASE_ID,
        "target_doc_id": DOC,
        "target_scope_level": "document",
        "target_provision_ref": None,
        "check_as_of_date": CHECK_DATE,
        "feedback_kind": "citation",
    }
    data.update(overrides)
    return CaseContext(**data)


def _draft(verdict: str, evidence_ids: list[int], *, locator: str = "trang 1", check_as_of_date: date | None = None):
    return DraftOutput(
        verdict=verdict,  # type: ignore[arg-type]
        check_as_of_date=check_as_of_date or CHECK_DATE,
        claims=[{"statement": "Kết luận kiểm tra", "evidence_ids": evidence_ids, "locator": locator}],
        missing_items=["Bổ sung nguồn hợp lệ"] if verdict == "unverified" else [],
        proposed_action="review",
        summary="Tóm tắt",
    )


def _approve(verdict: str, evidence_ids: list[int], **kwargs):
    return _draft(verdict, evidence_ids, **kwargs)


def test_verified_changed_accepts_all_four_official_change_kinds() -> None:
    for kind, effect in (
        ("amending_act", "amended"),
        ("repealing_act", "repealed"),
        ("consolidated_act", "replaced"),
        ("official_gazette", "suspended"),
    ):
        evidence = _evidence(
            1,
            kind=kind,
            facts=[_fact(effect=effect, effective_on="2026-12-01", history_through=None)],
        )
        decision = _approve("verified_changed", [1])
        result = evaluate_approval(decision, case=_case(), evidences=[evidence])
        assert result.allowed is True, kind
        assert result.policy_violations == []
        assert result.detail == ""
        assert result.verdict == "verified_changed"
        assert result.evidence_ids == [1]


def test_verified_changed_rejects_wrong_scope_provision_or_locator_and_missing_evidence() -> None:
    wrong_provision = _evidence(
        1,
        kind="amending_act",
        facts=[_fact(scope="clause", ref="Điều 9 Khoản 9", effect="amended", effective_on="2026-12-01")],
    )
    case_clause = _case(target_scope_level="clause", target_provision_ref="Điều 6 Khoản 2")
    mismatch = evaluate_approval(
        _approve("verified_changed", [1], locator="trang 1"),
        case=case_clause,
        evidences=[wrong_provision],
    )
    assert mismatch.allowed is False
    assert "scope_mismatch" in mismatch.policy_violations

    other_doc = _evidence(
        1,
        kind="amending_act",
        facts=[_fact(doc_id="100/2019/NĐ-CP", effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    assert "scope_mismatch" in evaluate_approval(
        _approve("verified_changed", [1]), case=_case(), evidences=[other_doc]
    ).policy_violations

    locator_wrong = _evidence(
        1,
        kind="amending_act",
        facts=[_fact(locator="trang 9", effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    result = evaluate_approval(
        _approve("verified_changed", [1], locator="trang 1"),
        case=_case(),
        evidences=[locator_wrong],
    )
    assert "locator_mismatch" in result.policy_violations

    foreign = _evidence(
        1,
        case_id=999,
        kind="amending_act",
        facts=[_fact(effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    result = evaluate_approval(_approve("verified_changed", [1]), case=_case(), evidences=[foreign])
    assert "evidence_not_found" in result.policy_violations

    missing = evaluate_approval(_approve("verified_changed", [42]), case=_case(), evidences=[locator_wrong])
    assert "evidence_not_found" in missing.policy_violations


def test_verified_changed_rejects_future_effective_and_non_change_kinds() -> None:
    future = _evidence(
        1,
        kind="amending_act",
        facts=[_fact(effect="amended", effective_on="2027-03-01", history_through=None)],
    )
    result = evaluate_approval(_approve("verified_changed", [1]), case=_case(), evidences=[future])
    assert result.allowed is False
    assert "missing_change_evidence" in result.policy_violations
    assert "effective_date_after_check" in result.policy_violations

    for kind in ("full_text", "metadata_property", "corpus_snapshot", "blocked_or_unreadable"):
        evidence = _evidence(
            1,
            kind=kind,
            facts=[_fact(effect="amended", effective_on="2026-12-01", history_through=None)],
        )
        result = evaluate_approval(_approve("verified_changed", [1]), case=_case(), evidences=[evidence])
        assert "missing_change_evidence" in result.policy_violations, kind

    draft_result = evaluate_draft(_approve("verified_changed", [1]), case=_case(), evidences=[future])
    assert draft_result.verdict == "unverified"
    assert draft_result.draft is not None
    assert draft_result.draft.verdict == "unverified"
    assert draft_result.draft.proposed_action == "defer_future_effective"
    assert "effective_date_after_check" in draft_result.draft.policy_violations
    assert draft_result.draft.missing_items

    non_future_downgrade = evaluate_draft(_approve("verified_no_change", [1]), case=_case(), evidences=[future])
    assert non_future_downgrade.draft is not None
    assert non_future_downgrade.draft.verdict == "unverified"
    assert non_future_downgrade.draft.proposed_action == "stop_unverified"


def test_verified_no_change_requires_history_through_check_and_official_origin() -> None:
    history = _evidence(
        1,
        kind="effectivity_history",
        facts=[_fact(effect="unchanged", history_through="2026-12-06")],
    )
    result = evaluate_approval(_approve("verified_no_change", [1]), case=_case(), evidences=[history])
    assert result.allowed is True
    assert result.verdict == "verified_no_change"

    fetcher_ok = _evidence(
        2, kind="effectivity_history", source_origin="fetcher", http_status=200,
        facts=[_fact(effect="unchanged", history_through="2026-12-06")],
    )
    assert evaluate_approval(_approve("verified_no_change", [2]), case=_case(), evidences=[fetcher_ok]).allowed is True

    fetcher_bad = _evidence(
        3, kind="effectivity_history", source_origin="fetcher", http_status=500,
        facts=[_fact(effect="unchanged", history_through="2026-12-06")],
    )
    assert "missing_effectivity_history" in evaluate_approval(
        _approve("verified_no_change", [3]), case=_case(), evidences=[fetcher_bad]
    ).policy_violations

    for kind in ("full_text", "metadata_property", "corpus_snapshot"):
        weak = _evidence(
            4,
            kind=kind,
            facts=[_fact(effect="unchanged", history_through="2026-12-06")],
        )
        result = evaluate_approval(_approve("verified_no_change", [4]), case=_case(), evidences=[weak])
        assert "missing_effectivity_history" in result.policy_violations, kind

    incomplete = _evidence(
        5,
        kind="effectivity_history",
        facts=[_fact(effect="unchanged", history_through="2026-12-05")],
    )
    assert "missing_effectivity_history" in evaluate_approval(
        _approve("verified_no_change", [5]), case=_case(), evidences=[incomplete]
    ).policy_violations


def test_equivalent_cross_check_and_future_change_support_no_change() -> None:
    for kind in ("consolidated_act", "official_gazette"):
        evidence = _evidence(
            1, kind=kind, facts=[_fact(effect="unchanged", history_through="2026-12-06")]
        )
        result = evaluate_approval(_approve("verified_no_change", [1]), case=_case(), evidences=[evidence])
        assert result.allowed is True

    future_in_history = _evidence(
        1,
        kind="effectivity_history",
        facts=[_fact(effect="amended", effective_on="2027-01-01", history_through="2026-12-06")],
    )
    result = evaluate_approval(_approve("verified_no_change", [1]), case=_case(), evidences=[future_in_history])
    assert result.allowed is True, result.policy_violations


def test_blocked_waf_blocks_history_only_without_replacement() -> None:
    blocked = _evidence(
        1,
        kind="blocked_or_unreadable",
        excerpt_text="source_blocked_waf: vbpl.vn 403",
    )
    history = _evidence(
        2, kind="effectivity_history", facts=[_fact(effect="unchanged", history_through="2026-12-06")]
    )
    result = evaluate_approval(
        _approve("verified_no_change", [2]), case=_case(), evidences=[blocked, history]
    )
    assert result.allowed is True

    draft = evaluate_draft(_approve("verified_no_change", [1]), case=_case(), evidences=[blocked])
    assert draft.verdict == "unverified"
    assert "missing_effectivity_history" in draft.policy_violations
    assert "source_blocked_waf" in draft.policy_violations


def test_rating_feedback_allows_only_triage_only() -> None:
    rating_case = _case(feedback_kind="rating")
    triage = DraftOutput(verdict="triage_only", check_as_of_date=CHECK_DATE, summary="Phân loại sơ bộ")
    result = evaluate_approval(triage, case=rating_case, evidences=[])
    assert result.allowed is True
    draft = evaluate_draft(triage, case=rating_case, evidences=[])
    assert draft.verdict == "triage_only"
    assert draft.policy_violations == []

    evidence = _evidence(1, facts=[_fact(effect="unchanged", history_through="2026-12-06")])
    rejected = evaluate_approval(_approve("verified_no_change", [1]), case=rating_case, evidences=[evidence])
    assert rejected.allowed is False
    assert "rating_requires_triage_only" in rejected.policy_violations

    draft_rejected = evaluate_draft(_approve("verified_no_change", [1]), case=rating_case, evidences=[evidence])
    assert draft_rejected.verdict == "unverified"
    assert "rating_requires_triage_only" in draft_rejected.policy_violations


def test_unverified_requires_missing_items_and_is_always_valid_otherwise() -> None:
    empty = DraftOutput(verdict="unverified", check_as_of_date=CHECK_DATE, missing_items=[])
    result = evaluate_approval(empty, case=_case(), evidences=[])
    assert result.allowed is False
    assert result.policy_violations == ["missing_items_required"]

    valid = DraftOutput(verdict="unverified", check_as_of_date=CHECK_DATE, missing_items=["Thiếu lịch sử"])
    assert evaluate_approval(valid, case=_case(), evidences=[]).allowed is True

    draft = evaluate_draft(empty, case=_case(), evidences=[])
    assert draft.verdict == "unverified"
    assert draft.draft is not None and draft.draft.missing_items


def test_unresolved_conflict_blocks_verified_conclusions_even_outside_claims() -> None:
    history = _evidence(
        1, kind="effectivity_history", facts=[_fact(effect="unchanged", history_through="2026-12-06")]
    )
    amendment = _evidence(
        2,
        kind="amending_act",
        facts=[_fact(effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    result = evaluate_approval(
        _approve("verified_changed", [2]), case=_case(), evidences=[history, amendment]
    )
    assert result.allowed is False
    assert "unresolved_conflict" in result.policy_violations
    assert set(result.evidence_ids) == {1, 2}

    draft = evaluate_draft(_approve("verified_changed", [2]), case=_case(), evidences=[history, amendment])
    assert draft.verdict == "unverified"
    assert "unresolved_conflict" in draft.policy_violations


def test_contradictory_facts_and_circular_resolutions_cannot_verify() -> None:
    unchanged = _fact(effect="unchanged", history_through="2026-12-06")
    changed = _fact(effect="amended", effective_on="2026-12-01", history_through=None)
    combined = _evidence(1, kind="official_gazette", facts=[unchanged, changed])
    separate = [
        _evidence(1, kind="effectivity_history", facts=[unchanged]),
        _evidence(2, kind="amending_act", facts=[changed]),
    ]
    for verdict, supporting, opposing in (("verified_changed", 2, 1), ("verified_no_change", 1, 2)):
        draft = evaluate_draft(_draft(verdict, [1]), case=_case(), evidences=[combined])
        assert "unresolved_conflict" in draft.policy_violations
        for left, right in ((supporting, opposing), (opposing, supporting)):
            result = evaluate_approval(
                _approve(verdict, [supporting]), case=_case(), evidences=separate,
                conflict_resolutions=[ConflictResolution(
                    conflicting_evidence_ids=[left], resolving_evidence_ids=[right], reason="Circular"
                )],
            )
            assert "unresolved_conflict" in result.policy_violations


def test_conflict_resolution_requires_grounded_basis_and_covers_every_conflict() -> None:
    history = _evidence(
        1, kind="metadata_property", facts=[_fact(effect="unchanged", history_through="2026-12-06")]
    )
    amendment = _evidence(
        2,
        kind="amending_act",
        facts=[_fact(effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    resolving = _evidence(
        3,
        kind="official_gazette",
        facts=[_fact(effect="repealed", effective_on="2026-12-02", history_through=None)],
    )
    evidences = [history, amendment, resolving]

    no_resolution = evaluate_approval(_approve("verified_changed", [2]), case=_case(), evidences=evidences)
    assert no_resolution.allowed is False
    assert "unresolved_conflict" in no_resolution.policy_violations

    bare_mark = ConflictResolution(
        conflicting_evidence_ids=[1, 2],
        resolving_evidence_ids=[3],
        reason="",
    )
    result = evaluate_approval(
        _approve("verified_changed", [2]),
        case=_case(),
        evidences=evidences,
        conflict_resolutions=[bare_mark],
    )
    assert result.allowed is False
    assert "invalid_conflict_resolution" in result.policy_violations
    assert "unresolved_conflict" in result.policy_violations

    weak_resolving = _evidence(
        4, kind="full_text", facts=[_fact(effect="unchanged", history_through="2026-12-06")]
    )
    weak = evaluate_approval(
        _approve("verified_changed", [2]),
        case=_case(),
        evidences=[*evidences, weak_resolving],
        conflict_resolutions=[
            ConflictResolution(
                conflicting_evidence_ids=[1, 2],
                resolving_evidence_ids=[4],
                reason="Đã xem xét lại",
            )
        ],
    )
    assert weak.allowed is False
    assert "unresolved_conflict" in weak.policy_violations
    assert "invalid_conflict_resolution" in weak.policy_violations

    valid = evaluate_approval(
        _approve("verified_changed", [2]),
        case=_case(),
        evidences=evidences,
        conflict_resolutions=[
            ConflictResolution(
                conflicting_evidence_ids=[1, 2],
                resolving_evidence_ids=[3],
                reason="Công báo sau cùng xác định thay đổi có hiệu lực từ 02/12/2026",
            )
        ],
    )
    assert valid.allowed is True, valid.policy_violations
    assert valid.evidence_ids == [1, 2, 3]
    assert valid.conflict_resolutions[0].reason


def test_resolution_must_reference_case_evidence_distinct_from_conflicting_pair() -> None:
    history = _evidence(
        1, kind="metadata_property", facts=[_fact(effect="unchanged", history_through="2026-12-06")]
    )
    amendment = _evidence(
        2,
        kind="amending_act",
        facts=[_fact(effect="amended", effective_on="2026-12-01", history_through=None)],
    )
    foreign_resolving = _evidence(
        3,
        case_id=999,
        kind="official_gazette",
        facts=[_fact(effect="repealed", effective_on="2026-12-02", history_through=None)],
    )
    result = evaluate_approval(
        _approve("verified_changed", [2]),
        case=_case(),
        evidences=[history, amendment, foreign_resolving],
        conflict_resolutions=[
            ConflictResolution(
                conflicting_evidence_ids=[1, 2],
                resolving_evidence_ids=[3],
                reason="Nguồn ngoài hồ sơ",
            )
        ],
    )
    assert result.allowed is False
    assert "invalid_conflict_resolution" in result.policy_violations
    assert "unresolved_conflict" in result.policy_violations


def test_draft_downgrades_with_multiple_violations_and_vietnamese_detail() -> None:
    wrong_scope = _evidence(
        1,
        kind="full_text",
        facts=[_fact(scope="clause", ref="Điều 99 Khoản 9")],
    )
    draft = _approve("verified_changed", [1], check_as_of_date=date(2026, 12, 7))
    result = evaluate_draft(draft, case=_case(), evidences=[wrong_scope])
    assert result.verdict == "unverified"
    assert result.draft is not None
    assert result.draft.verdict == "unverified"
    assert result.allowed is False
    for code in ("check_date_mismatch", "scope_mismatch", "missing_change_evidence"):
        assert code in result.policy_violations
    assert "Mốc kiểm tra" in result.detail
    assert "Vui lòng" in result.detail
    assert len(result.policy_violations) >= 3


def test_approval_multiple_reasons_returns_non_empty_detail_and_all_codes() -> None:
    evidence = _evidence(1, kind="amending_act", facts=[_fact(effect="amended", effective_on="2027-01-01")])
    result = evaluate_approval(_approve("verified_changed", [1]), case=_case(), evidences=[evidence])
    assert result.allowed is False
    assert len(result.policy_violations) == 2
    assert result.detail
    assert result.policy_violations[0] in ("missing_change_evidence", "effective_date_after_check")


def test_invalid_fact_shapes_are_fail_closed() -> None:
    malformed = _evidence(1, kind="effectivity_history", facts=[])
    malformed["facts_json"] = [{"target_doc_id": DOC, "effect": "unchanged"}]
    result = evaluate_approval(_approve("verified_no_change", [1]), case=_case(), evidences=[malformed])
    assert result.allowed is False
    assert "invalid_evidence_fact" in result.policy_violations
    assert "scope_mismatch" in result.policy_violations or "missing_effectivity_history" in result.policy_violations
