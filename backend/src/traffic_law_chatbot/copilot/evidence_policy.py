"""`EvidencePolicy` tất định cho bản nháp AI và thao tác duyệt/đính chính (ADR-0015 §2).

Không phụ thuộc LLM, HTTP hay DB: chỉ nhận hồ sơ đã đóng băng cùng các dòng
`copilot_evidences` (dữ kiện §3.1) do tầng repository đọc ra.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from traffic_law_chatbot.copilot.types import (
    CaseContext,
    ConflictResolution,
    DraftClaim,
    DraftOutput,
    EvidenceFact,
    EvidenceSource,
    PolicyResult,
    Verdict,
)

CHANGED_EFFECTS: frozenset[str] = frozenset({"amended", "repealed", "replaced", "suspended"})
NO_CHANGE_EVIDENCE_KINDS: frozenset[str] = frozenset(
    {"effectivity_history", "consolidated_act", "official_gazette"}
)
CHANGE_EVIDENCE_KINDS: frozenset[str] = frozenset(
    {"amending_act", "repealing_act", "consolidated_act", "official_gazette"}
)
VERIFIED_VERDICTS: frozenset[str] = frozenset({"verified_no_change", "verified_changed"})

VIOLATION_MESSAGES: dict[str, str] = {
    "missing_claims": (
        "Chưa có nhận định nào gắn căn cứ cho kết luận này. "
        "Vui lòng bổ sung nhận định kèm bằng chứng và vị trí trích dẫn."
    ),
    "evidence_not_found": (
        "Nhận định tham chiếu bằng chứng không thuộc hồ sơ này. "
        "Vui lòng chỉ liên kết bằng chứng đã lưu trong đúng hồ sơ."
    ),
    "scope_mismatch": (
        "Bằng chứng không khớp số hiệu văn bản hoặc phạm vi điều/khoản/điểm cần kiểm tra. "
        "Vui lòng đối chiếu lại đối tượng và phạm vi."
    ),
    "locator_mismatch": (
        "Trích dẫn vị trí không khớp dữ kiện nguồn đã xác nhận. "
        "Vui lòng ghi đúng vị trí trích dẫn trong nguồn."
    ),
    "missing_effectivity_history": (
        "Thiếu lịch sử hiệu lực đến ngày kiểm tra. "
        "Vui lòng bổ sung nguồn lịch sử hiệu lực hoặc văn bản đối chiếu tương đương đủ mốc; "
        "toàn văn hoặc trang thuộc tính đơn thuần không đủ."
    ),
    "missing_change_evidence": (
        "Thiếu văn bản sửa đổi, bãi bỏ, hợp nhất hoặc Công báo nêu rõ thay đổi có hiệu lực. "
        "Vui lòng bổ sung nguồn thay đổi chính thức đúng phạm vi."
    ),
    "effective_date_after_check": (
        "Ngày hiệu lực của thay đổi còn sau ngày kiểm tra. "
        "Vui lòng ghi nhận là hiệu lực tương lai hoặc kiểm tra lại mốc ngày."
    ),
    "source_blocked_waf": (
        "Nguồn lịch sử bị chặn (source_blocked_waf) nên chưa xác minh được. "
        "Vui lòng bổ sung nguồn thay thế hoặc nhập thủ công."
    ),
    "missing_items_required": (
        "Kết luận chưa xác minh phải nêu rõ phần còn thiếu. "
        "Vui lòng liệt kê missing_items."
    ),
    "rating_requires_triage_only": (
        "Phản hồi đánh giá chung chỉ được phân loại sơ bộ (triage_only), không kết luận hiệu lực pháp lý. "
        "Vui lòng chuyển về triage_only."
    ),
    "unresolved_conflict": (
        "Còn mâu thuẫn chưa giải quyết giữa các nguồn về đối tượng, phạm vi hoặc mốc kiểm tra. "
        "Vui lòng bổ sung căn cứ giải quyết xung đột."
    ),
    "invalid_conflict_resolution": (
        "Giải trình mâu thuẫn chưa đủ căn cứ làm rõ đối tượng, phạm vi và ngày áp dụng. "
        "Vui lòng gắn nguồn giải quyết cụ thể trong cùng hồ sơ."
    ),
    "invalid_evidence_fact": (
        "Dữ kiện bằng chứng không hợp lệ theo mẫu §3.1. "
        "Vui lòng nhập lại đúng cấu trúc dữ kiện."
    ),
    "check_date_mismatch": (
        "Mốc kiểm tra của kết luận khác mốc đã chốt trong hồ sơ. "
        "Vui lòng dùng đúng check_as_of_date của hồ sơ."
    ),
}


def _norm_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.strip().casefold().split())


def _norm_ref(value: str | None) -> str | None:
    normalized = _norm_text(value)
    return normalized or None


def _as_mapping(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        if isinstance(dumped, dict):
            return dumped
    fields = (
        "id",
        "case_id",
        "target_doc_id",
        "target_scope_level",
        "target_provision_ref",
        "check_as_of_date",
        "feedback_kind",
        "source_origin",
        "evidence_kind",
        "facts_json",
        "facts",
        "http_status",
        "url",
        "excerpt_text",
        "sha256",
        "accessed_at",
        "pinned_for_approval",
    )
    return {field: getattr(value, field) for field in fields if hasattr(value, field)}


def coerce_case(case: CaseContext | Mapping[str, Any] | object) -> CaseContext:
    if isinstance(case, CaseContext):
        return case
    data = _as_mapping(case)
    if "case_id" not in data and "id" in data:
        data["case_id"] = data["id"]
    return CaseContext.model_validate(data)


def coerce_evidence_sources(
    evidences: Sequence[EvidenceSource | Mapping[str, Any] | object],
) -> tuple[list[EvidenceSource], int]:
    """Chuẩn hoá dòng bằng chứng; trả (danh sách hợp lệ, số dòng có dữ kiện lỗi)."""
    result: list[EvidenceSource] = []
    invalid_facts = 0
    for raw in evidences:
        if isinstance(raw, EvidenceSource):
            result.append(raw)
            invalid_facts += raw.invalid_fact_count
            continue
        data = _as_mapping(raw)
        raw_facts = data.get("facts", data.get("facts_json", []))
        valid_facts: list[EvidenceFact] = []
        if isinstance(raw_facts, Sequence) and not isinstance(raw_facts, (str, bytes)):
            for item in raw_facts:
                try:
                    if isinstance(item, EvidenceFact):
                        valid_facts.append(item)
                    else:
                        valid_facts.append(EvidenceFact.model_validate(item))
                except Exception:
                    invalid_facts += 1
        else:
            invalid_facts += 1
        try:
            source_id = int(data.get("id", 0))
        except (TypeError, ValueError):
            source_id = 0
        try:
            case_id = int(data.get("case_id", 0) or 0)
        except (TypeError, ValueError):
            case_id = 0
        result.append(
            EvidenceSource(
                id=source_id,
                case_id=case_id,
                source_origin=str(data.get("source_origin") or ""),
                evidence_kind=str(data.get("evidence_kind") or ""),
                facts=valid_facts,
                invalid_fact_count=0,
                http_status=data.get("http_status"),
                url=data.get("url"),
                excerpt_text=data.get("excerpt_text"),
                sha256=data.get("sha256"),
                accessed_at=data.get("accessed_at"),
                pinned_for_approval=bool(data.get("pinned_for_approval", False)),
            )
        )
    return result, invalid_facts


def _belongs_to_case(evidence: EvidenceSource, case: CaseContext) -> bool:
    if case.case_id and evidence.case_id:
        return evidence.case_id == case.case_id
    return True


def _same_doc(left: str, right: str) -> bool:
    return bool(_norm_text(left)) and _norm_text(left) == _norm_text(right)


def _fact_matches_case_scope(fact: EvidenceFact, case: CaseContext) -> bool:
    if not _same_doc(fact.target_doc_id, case.target_doc_id):
        return False
    if fact.target_scope_level != case.target_scope_level:
        return False
    return _norm_ref(fact.target_provision_ref) == _norm_ref(case.target_provision_ref)


def _is_prefix_ref(broader: str, narrower: str) -> bool:
    if narrower == broader:
        return True
    if not narrower.startswith(broader) or len(narrower) <= len(broader):
        return False
    return narrower[len(broader)] in {" ", ".", ",", ";", "/", "-"}


def _fact_scope_overlaps_case(fact: EvidenceFact, case: CaseContext) -> bool:
    if not _same_doc(fact.target_doc_id, case.target_doc_id):
        return False
    if fact.target_scope_level == case.target_scope_level:
        return _norm_ref(fact.target_provision_ref) == _norm_ref(case.target_provision_ref)
    if fact.target_scope_level == "document" or case.target_scope_level == "document":
        return True
    left = _norm_ref(fact.target_provision_ref)
    right = _norm_ref(case.target_provision_ref)
    if not left or not right:
        return False
    return _is_prefix_ref(left, right) or _is_prefix_ref(right, left)


def _fact_scopes_overlap(left: EvidenceFact, right: EvidenceFact) -> bool:
    if not _same_doc(left.target_doc_id, right.target_doc_id):
        return False
    if left.target_scope_level == right.target_scope_level:
        return _norm_ref(left.target_provision_ref) == _norm_ref(right.target_provision_ref)
    if left.target_scope_level == "document" or right.target_scope_level == "document":
        return True
    left_ref = _norm_ref(left.target_provision_ref)
    right_ref = _norm_ref(right.target_provision_ref)
    if not left_ref or not right_ref:
        return False
    return _is_prefix_ref(left_ref, right_ref) or _is_prefix_ref(right_ref, left_ref)


def _official_origin(evidence: EvidenceSource) -> bool:
    if evidence.source_origin == "admin_manual":
        return True
    return evidence.source_origin == "fetcher" and evidence.http_status == 200


def _effective_change(fact: EvidenceFact, check_date: date) -> bool:
    return (
        fact.effect in CHANGED_EFFECTS
        and fact.effective_on is not None
        and fact.effective_on <= check_date
    )


def _unchanged_covers_check(fact: EvidenceFact, check_date: date) -> bool:
    if fact.effect != "unchanged":
        return False
    return fact.history_through is None or fact.history_through >= check_date


def _facts_conflict(left: EvidenceFact, right: EvidenceFact, check_date: date) -> bool:
    if left.effect == right.effect:
        return False
    if _unchanged_covers_check(left, check_date) and _effective_change(right, check_date):
        return True
    if _unchanged_covers_check(right, check_date) and _effective_change(left, check_date):
        return True
    if _effective_change(left, check_date) and _effective_change(right, check_date):
        if "suspended" in {left.effect, right.effect}:
            return True
        return left.effective_on == right.effective_on
    return False


def _detect_conflicts(
    evidences: Sequence[EvidenceSource],
    case: CaseContext,
) -> list[tuple[int, int]]:
    conflicts: set[tuple[int, int]] = set()
    for index, left in enumerate(evidences):
        if not _belongs_to_case(left, case):
            continue
        for right in evidences[index + 1 :]:
            if not _belongs_to_case(right, case) or left.id == right.id:
                continue
            found = False
            for left_fact in left.facts:
                if not _fact_scope_overlaps_case(left_fact, case):
                    continue
                for right_fact in right.facts:
                    if not _fact_scope_overlaps_case(right_fact, case):
                        continue
                    if _fact_scopes_overlap(left_fact, right_fact) and _facts_conflict(
                        left_fact, right_fact, case.check_as_of_date
                    ):
                        found = True
                        break
                if found:
                    break
            if found:
                conflicts.add((min(left.id, right.id), max(left.id, right.id)))
    return sorted(conflicts)


def _has_blocked_source(evidences: Sequence[EvidenceSource], case: CaseContext) -> bool:
    for evidence in evidences:
        if not _belongs_to_case(evidence, case):
            continue
        if evidence.evidence_kind == "blocked_or_unreadable":
            return True
        marker = f"{evidence.excerpt_text or ''} {evidence.url or ''}".casefold()
        if "source_blocked_waf" in marker:
            return True
    return False


def _claim_evidence_ids(claims: Sequence[DraftClaim]) -> list[int]:
    seen: set[int] = set()
    ordered: list[int] = []
    for claim in claims:
        for evidence_id in claim.evidence_ids:
            if evidence_id not in seen:
                seen.add(evidence_id)
                ordered.append(evidence_id)
    return ordered


def _validate_claims(
    claims: Sequence[DraftClaim],
    *,
    case: CaseContext,
    evidence_by_id: Mapping[int, EvidenceSource],
    add_violation: Any,
) -> list[tuple[EvidenceSource, list[EvidenceFact]]]:
    support: list[tuple[EvidenceSource, list[EvidenceFact]]] = []
    for claim in claims:
        if not claim.evidence_ids:
            add_violation("evidence_not_found")
            continue
        claim_ok = True
        matched: list[tuple[EvidenceSource, list[EvidenceFact]]] = []
        for evidence_id in claim.evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None or not _belongs_to_case(evidence, case):
                add_violation("evidence_not_found")
                claim_ok = False
                continue
            matching_scope = [fact for fact in evidence.facts if _fact_matches_case_scope(fact, case)]
            if not matching_scope:
                add_violation("scope_mismatch")
                claim_ok = False
                continue
            if not claim.locator.strip():
                add_violation("locator_mismatch")
                claim_ok = False
                continue
            normalized_locator = _norm_text(claim.locator)
            matching_locator = [
                fact for fact in matching_scope if _norm_text(fact.locator) == normalized_locator
            ]
            if not matching_locator:
                add_violation("locator_mismatch")
                claim_ok = False
                continue
            matched.append((evidence, matching_locator))
        if claim_ok:
            support.extend(matched)
    return support


def _qualifies_no_change(
    evidence: EvidenceSource,
    facts: Sequence[EvidenceFact],
    case: CaseContext,
) -> bool:
    if not _official_origin(evidence):
        return False
    if evidence.evidence_kind not in NO_CHANGE_EVIDENCE_KINDS:
        return False
    for fact in facts:
        if fact.history_through is None or fact.history_through < case.check_as_of_date:
            continue
        if fact.effect == "unchanged":
            return True
        if (
            fact.effect in CHANGED_EFFECTS
            and fact.effective_on is not None
            and fact.effective_on > case.check_as_of_date
        ):
            return True
    return False


def _validate_resolutions(
    resolutions: Sequence[ConflictResolution],
    *,
    case: CaseContext,
    evidence_by_id: Mapping[int, EvidenceSource],
    conflicts: Sequence[tuple[int, int]],
    add_violation: Any,
) -> list[ConflictResolution]:
    valid_resolutions: list[ConflictResolution] = []
    conflict_pairs = set(conflicts)
    for resolution in resolutions:
        conflicting = list(dict.fromkeys(resolution.conflicting_evidence_ids))
        resolving = list(dict.fromkeys(resolution.resolving_evidence_ids))
        reason = resolution.reason.strip()
        if not conflicting or not resolving or not reason:
            add_violation("invalid_conflict_resolution")
            continue
        ids = conflicting + resolving
        if any(eid not in evidence_by_id or not _belongs_to_case(evidence_by_id[eid], case) for eid in ids):
            add_violation("invalid_conflict_resolution")
            continue
        if all(eid in conflicting for eid in resolving):
            add_violation("invalid_conflict_resolution")
            continue
        conflicting_facts = [
            fact
            for eid in conflicting
            for fact in evidence_by_id[eid].facts
            if _fact_scope_overlaps_case(fact, case)
        ]
        if not conflicting_facts:
            add_violation("invalid_conflict_resolution")
            continue
        conflicting_set = set(conflicting)
        resolving_set = set(resolving)
        covers_any = any(
            (left in conflicting_set and right in conflicting_set)
            or (left in conflicting_set and right in resolving_set)
            or (left in resolving_set and right in conflicting_set)
            for left, right in conflict_pairs
        )
        if not covers_any:
            add_violation("invalid_conflict_resolution")
            continue
        basis_ok = False
        for resolving_id in resolving:
            if resolving_id in conflicting:
                continue
            resolving_evidence = evidence_by_id[resolving_id]
            if not _official_origin(resolving_evidence):
                continue
            if resolving_evidence.evidence_kind not in (
                NO_CHANGE_EVIDENCE_KINDS | CHANGE_EVIDENCE_KINDS
            ):
                continue
            for resolving_fact in resolving_evidence.facts:
                if not _fact_scope_overlaps_case(resolving_fact, case):
                    continue
                if not any(_fact_scopes_overlap(resolving_fact, other) for other in conflicting_facts):
                    continue
                dated = (
                    resolving_fact.effective_on is not None
                    or (
                        resolving_fact.history_through is not None
                        and resolving_fact.history_through >= case.check_as_of_date
                    )
                )
                if dated:
                    basis_ok = True
                    break
            if basis_ok:
                break
        if not basis_ok:
            add_violation("invalid_conflict_resolution")
            continue
        valid_resolutions.append(
            ConflictResolution(
                conflicting_evidence_ids=conflicting,
                resolving_evidence_ids=resolving,
                reason=reason,
            )
        )
    return valid_resolutions


def _evaluate(
    decision: DraftOutput,
    *,
    case: CaseContext,
    evidences: Sequence[EvidenceSource | Mapping[str, Any] | object],
    feedback_kind: str | None,
    is_draft: bool,
    conflict_resolutions: Sequence[ConflictResolution],
) -> PolicyResult:
    violations: list[str] = []

    def add_violation(code: str) -> None:
        if code not in violations:
            violations.append(code)

    sources, invalid_fact_total = coerce_evidence_sources(evidences)
    effective_feedback_kind = feedback_kind or case.feedback_kind
    if invalid_fact_total:
        add_violation("invalid_evidence_fact")
    if decision.check_as_of_date is not None and decision.check_as_of_date != case.check_as_of_date:
        add_violation("check_date_mismatch")

    evidence_by_id: dict[int, EvidenceSource] = {}
    for evidence in sources:
        if evidence.id in evidence_by_id:
            if evidence.case_id == case.case_id:
                evidence_by_id[evidence.id] = evidence
            continue
        evidence_by_id[evidence.id] = evidence

    claims = list(decision.claims)
    support = _validate_claims(
        claims,
        case=case,
        evidence_by_id=evidence_by_id,
        add_violation=add_violation,
    )

    def supports_verdict(verdict: Verdict) -> None:
        if verdict == "verified_no_change":
            if not claims:
                add_violation("missing_claims")
            qualifying = any(
                _qualifies_no_change(evidence, facts, case) for evidence, facts in support
            )
            if not qualifying:
                add_violation("missing_effectivity_history")
                if _has_blocked_source(sources, case):
                    add_violation("source_blocked_waf")
        elif verdict == "verified_changed":
            if not claims:
                add_violation("missing_claims")
            qualifying = False
            future_only = False
            for evidence, facts in support:
                if not _official_origin(evidence):
                    continue
                if evidence.evidence_kind not in CHANGE_EVIDENCE_KINDS:
                    continue
                for fact in facts:
                    if fact.effect not in CHANGED_EFFECTS or fact.effective_on is None:
                        continue
                    if fact.effective_on <= case.check_as_of_date:
                        qualifying = True
                    else:
                        future_only = True
            if not qualifying:
                add_violation("missing_change_evidence")
                if future_only:
                    add_violation("effective_date_after_check")
        elif verdict == "unverified" and not any(item.strip() for item in decision.missing_items):
            add_violation("missing_items_required")

    supports_verdict(decision.verdict)

    if effective_feedback_kind == "rating" and decision.verdict != "triage_only":
        add_violation("rating_requires_triage_only")

    conflicts = _detect_conflicts(sources, case)
    valid_resolutions: list[ConflictResolution] = []
    if decision.verdict in VERIFIED_VERDICTS:
        if is_draft:
            if conflicts:
                add_violation("unresolved_conflict")
        else:
            valid_resolutions = _validate_resolutions(
                conflict_resolutions,
                case=case,
                evidence_by_id=evidence_by_id,
                conflicts=conflicts,
                add_violation=add_violation,
            )
            covered_pairs: set[tuple[int, int]] = set()
            for resolution in valid_resolutions:
                conflicting_ids = set(resolution.conflicting_evidence_ids)
                resolving_ids = set(resolution.resolving_evidence_ids)
                for left, right in conflicts:
                    if (
                        (left in conflicting_ids and right in conflicting_ids)
                        or (left in conflicting_ids and right in resolving_ids)
                        or (left in resolving_ids and right in conflicting_ids)
                    ):
                        covered_pairs.add((left, right))
            if any(pair not in covered_pairs for pair in conflicts):
                add_violation("unresolved_conflict")
    elif not is_draft and conflict_resolutions:
        # Không có kết luận verified_* thì giải trình xung đột không có tác dụng mở khóa;
        # vẫn kiểm tra cấu trúc để không lưu giải trình rỗng/không có căn cứ.
        _validate_resolutions(
            conflict_resolutions,
            case=case,
            evidence_by_id=evidence_by_id,
            conflicts=conflicts,
            add_violation=add_violation,
        )

    # Tập bằng chứng gắn với phiếu duyệt: bằng chứng được trích dẫn, bằng chứng mâu thuẫn
    # và nguồn giải quyết đều phải giữ lâu dài cùng phiếu.
    approval_evidence: set[int] = set()
    for evidence_id in _claim_evidence_ids(claims):
        evidence = evidence_by_id.get(evidence_id)
        if evidence is not None and _belongs_to_case(evidence, case):
            approval_evidence.add(evidence_id)
    for left, right in conflicts:
        approval_evidence.add(left)
        approval_evidence.add(right)
    for resolution in valid_resolutions:
        approval_evidence.update(resolution.conflicting_evidence_ids)
        approval_evidence.update(resolution.resolving_evidence_ids)

    final_verdict: Verdict = decision.verdict
    result_missing_items = list(decision.missing_items)
    draft_model: DraftOutput | None = None
    if is_draft:
        if violations and decision.verdict != "unverified":
            final_verdict = "unverified"
        if violations:
            for code in violations:
                message = VIOLATION_MESSAGES.get(code, code)
                if message not in result_missing_items:
                    result_missing_items.append(message)
        draft_model = decision.model_copy(
            update={
                "verdict": final_verdict,
                "check_as_of_date": case.check_as_of_date,
                "missing_items": result_missing_items,
                "policy_violations": list(violations),
            }
        )
    else:
        draft_model = decision.model_copy(
            update={
                "check_as_of_date": case.check_as_of_date,
                "policy_violations": list(violations),
            }
        )

    violations_for_result = list(violations)
    detail = " ".join(VIOLATION_MESSAGES.get(code, code) for code in violations_for_result)
    return PolicyResult(
        allowed=not violations_for_result,
        verdict=final_verdict,
        policy_violations=violations_for_result,
        detail=detail,
        missing_items=result_missing_items,
        draft=draft_model,
        evidence_ids=sorted(approval_evidence),
        conflict_resolutions=valid_resolutions,
    )


def evaluate_draft(
    draft: DraftOutput,
    *,
    case: CaseContext | Mapping[str, Any] | object,
    evidences: Sequence[EvidenceSource | Mapping[str, Any] | object],
    feedback_kind: str | None = None,
) -> PolicyResult:
    """Kiểm tra nháp AI; vi phạm bị hạ về `unverified` kèm `policy_violations`."""
    return _evaluate(
        draft,
        case=coerce_case(case),
        evidences=evidences,
        feedback_kind=feedback_kind,
        is_draft=True,
        conflict_resolutions=(),
    )


def evaluate_approval(
    decision: DraftOutput,
    *,
    case: CaseContext | Mapping[str, Any] | object,
    evidences: Sequence[EvidenceSource | Mapping[str, Any] | object],
    conflict_resolutions: Sequence[ConflictResolution | Mapping[str, Any]] = (),
    feedback_kind: str | None = None,
) -> PolicyResult:
    """Kiểm tra quyết định duyệt/đính chính; `allowed=False` ⇒ API trả `422`."""
    normalized_resolutions = [
        item if isinstance(item, ConflictResolution) else ConflictResolution.model_validate(item)
        for item in conflict_resolutions
    ]
    return _evaluate(
        decision,
        case=coerce_case(case),
        evidences=evidences,
        feedback_kind=feedback_kind,
        is_draft=False,
        conflict_resolutions=normalized_resolutions,
    )
