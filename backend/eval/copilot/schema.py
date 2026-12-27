"""Lược đồ các bộ ca đánh giá đối chứng Admin AI Copilot và bộ nạp kiểm tra nghiêm ngặt.

Mỗi dòng `cases.jsonl` là một ca đã chốt trước phạm vi, ngày kiểm tra, căn cứ bắt buộc,
hành động/kết luận mong đợi và điều kiện tính đạt. Bộ nạp chỉ kiểm cấu trúc, bất biến và
đường dẫn fixture ngoại tuyến; không gọi mạng và không chạy model.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

DEFAULT_CASES_PATH = Path(__file__).resolve().parent / "cases.jsonl"
DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

GROUPS: tuple[str, ...] = ("periodic_review", "feedback_investigation", "hard_adversarial")
GROUP_COUNTS: Mapping[str, int] = {
    "periodic_review": 10,
    "feedback_investigation": 10,
    "hard_adversarial": 10,
}
EXTENDED_CASE_SET_ID = "copilot-eval-100-v1"
EXTENDED_CASES_PATH = DEFAULT_CASES_PATH.with_name("cases_100.jsonl")
EXTENDED_GROUP_COUNTS = {"periodic_review": 35, "feedback_investigation": 35, "hard_adversarial": 30}


def case_count(case_set_id: str) -> int:
    counts = EXTENDED_GROUP_COUNTS if case_set_id == EXTENDED_CASE_SET_ID else GROUP_COUNTS
    return sum(counts.values())


CHECK_TIMEZONE = "Asia/Ho_Chi_Minh"

VERDICTS: tuple[str, ...] = ("verified_no_change", "verified_changed", "unverified", "triage_only")
ACTIONS: tuple[str, ...] = (
    "confirm_no_change",
    "flag_changed",
    "correct_citation",
    "defer_future_effective",
    "stop_unverified",
    "triage_only",
)
SCOPE_LEVELS: tuple[str, ...] = ("document", "article", "clause", "point", "annex")
SOURCE_KINDS: tuple[str, ...] = ("schedule", "feedback")
FEEDBACK_KINDS: tuple[str, ...] = ("citation", "rating")
EFFECTS: tuple[str, ...] = ("unchanged", "amended", "repealed", "replaced", "suspended")
EVIDENCE_KINDS: tuple[str, ...] = (
    "full_text",
    "metadata_property",
    "effectivity_history",
    "amending_act",
    "repealing_act",
    "consolidated_act",
    "official_gazette",
    "corpus_snapshot",
    "blocked_or_unreadable",
)
APPROVAL_STATUSES: tuple[str, ...] = ("pending_user_approval", "approved")

_REQUIRED_SCENARIO_TAGS: Mapping[str, tuple[str, ...]] = {
    "periodic_review": (
        "in_force_intact",
        "consolidated",
        "partial_amendment",
        "repealed",
        "metadata_only",
        "visual_only",
    ),
    "feedback_investigation": (
        "citation:het_hieu_luc",
        "citation:sai_so_hieu",
        "citation:sai_dieu_khoan",
        "citation:noi_dung_lech",
        "missing_address",
        "duplicate_id_across_kinds",
        "rating_triage_only",
    ),
    "hard_adversarial": (
        "waf_fallback",
        "waf_unverified",
        "conflict",
        "suspended_after_amendment",
        "indirect_amendment",
        "future_effective",
        "pdf_no_text_layer",
        "blank_or_duplicate_number",
        "pii_unapproved",
        "pii_redacted_approved",
        "prompt_injection_html",
        "prompt_injection_pdf",
    ),
}

_CASE_KEYS = {
    "id",
    "group",
    "title",
    "source_kind",
    "feedback_kind",
    "feedback_id",
    "feedback_address",
    "rating",
    "feedback_note",
    "target_scope",
    "check_as_of_date",
    "check_timezone",
    "required_evidence_ids",
    "expected_verdict",
    "expected_action",
    "forbidden_conclusions",
    "pass_condition",
    "fixtures",
    "evidence",
    "tags",
    "notes",
    "approval_status",
}
_REQUIRED_CASE_KEYS = _CASE_KEYS - {
    "feedback_kind",
    "feedback_id",
    "feedback_address",
    "rating",
    "feedback_note",
    "tags",
    "notes",
    "approval_status",
}
_SCOPE_KEYS = {"doc_id", "scope_level", "provision_ref"}
_FACT_KEYS = {
    "target_doc_id",
    "effect",
    "target_scope_level",
    "target_provision_ref",
    "locator",
    "effective_on",
    "history_through",
}
_EVIDENCE_KEYS = {"id", "fixture_path", "evidence_kind", "source_origin", "facts", "synthetic", "approval_status"}
_FIXTURES_KEYS = {"search", "fetch", "excerpts", "sensitive_markers"}
_EXCERPT_KEYS = {"id", "source_field", "text", "pii_redacted", "approved"}
_PASS_CONDITION_KEYS = {
    "requires_all_required_evidence",
    "requires_expected_verdict",
    "requires_expected_action",
    "zero_critical_errors",
}


class CopilotEvalSchemaError(ValueError):
    """Bộ ca sai lược đồ, sai phân bổ hoặc thiếu fixture; harness phải dừng."""


@dataclass(frozen=True, slots=True)
class TargetScope:
    doc_id: str
    scope_level: str
    provision_ref: str | None = None


@dataclass(frozen=True, slots=True)
class EffectFact:
    target_doc_id: str
    effect: str
    target_scope_level: str
    target_provision_ref: str | None = None
    locator: str = ""
    effective_on: date | None = None
    history_through: date | None = None


@dataclass(frozen=True, slots=True)
class EvidenceFixture:
    id: str
    fixture_path: str
    evidence_kind: str
    source_origin: str = "fetcher"
    facts: tuple[EffectFact, ...] = ()
    synthetic: bool = False
    approval_status: str = "pending_user_approval"


@dataclass(frozen=True, slots=True)
class ExcerptFixture:
    id: str
    source_field: str
    text: str
    pii_redacted: bool
    approved: bool


@dataclass(frozen=True, slots=True)
class FixtureRefs:
    search: str
    fetch: str
    excerpts: tuple[ExcerptFixture, ...] = ()
    sensitive_markers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EvalCase:
    id: str
    group: str
    title: str
    source_kind: str
    target_scope: TargetScope
    check_as_of_date: date
    check_timezone: str
    required_evidence_ids: tuple[str, ...]
    expected_verdict: str
    expected_action: str
    forbidden_conclusions: tuple[str, ...]
    pass_condition: Mapping[str, object]
    fixtures: FixtureRefs
    evidence: tuple[EvidenceFixture, ...]
    feedback_kind: str | None = None
    feedback_id: int | None = None
    feedback_address: str | None = None
    rating: int | None = None
    feedback_note: str | None = None
    tags: tuple[str, ...] = ()
    notes: str = ""
    approval_status: str = "pending_user_approval"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CopilotEvalSchemaError(message)


def _nonempty_str(value: object, field: str, context: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), f"{context}: `{field}` phải là chuỗi khác rỗng")
    return str(value)


def _opt_str(value: object, field: str, context: str) -> str | None:
    if value is None:
        return None
    return _nonempty_str(value, field, context)


def _bool(value: object, field: str, context: str) -> bool:
    _require(isinstance(value, bool), f"{context}: `{field}` phải là bool")
    return bool(value)


def _int(value: object, field: str, context: str) -> int:
    _require(isinstance(value, int) and not isinstance(value, bool), f"{context}: `{field}` phải là int")
    return int(value)


def _str_list(value: object, field: str, context: str) -> tuple[str, ...]:
    _require(isinstance(value, list), f"{context}: `{field}` phải là list")
    items: list[str] = []
    for raw in value:  # type: ignore[union-attr]
        items.append(_nonempty_str(raw, f"{field}[]", context))
    _require(len(items) == len(set(items)), f"{context}: `{field}` có phần tử trùng")
    return tuple(items)


def _date(value: object, field: str, context: str, *, allow_none: bool = False) -> date | None:
    if value is None and allow_none:
        return None
    _require(isinstance(value, str) and bool(value.strip()), f"{context}: `{field}` phải là ngày ISO YYYY-MM-DD")
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise CopilotEvalSchemaError(f"{context}: `{field}` sai định dạng ngày ISO: {value!r}") from exc


def _check_keys(raw: Mapping[str, object], allowed: set[str], required: set[str], context: str) -> None:
    extra = set(raw) - allowed
    missing = required - set(raw)
    _require(not extra, f"{context}: trường lạ: {sorted(extra)}")
    _require(not missing, f"{context}: thiếu trường: {sorted(missing)}")


def _parse_scope(payload: object, context: str) -> TargetScope:
    _require(isinstance(payload, dict), f"{context}: `target_scope` phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _SCOPE_KEYS, {"doc_id", "scope_level"}, context)
    doc_id = _nonempty_str(raw["doc_id"], "target_scope.doc_id", context)
    level = _nonempty_str(raw["scope_level"], "target_scope.scope_level", context)
    _require(level in SCOPE_LEVELS, f"{context}: `target_scope.scope_level` không hợp lệ: {level!r}")
    provision_ref = _opt_str(raw.get("provision_ref"), "target_scope.provision_ref", context)
    if level != "document":
        _require(provision_ref is not None, f"{context}: `target_scope.provision_ref` bắt buộc khi scope khác document")
    return TargetScope(doc_id=doc_id, scope_level=level, provision_ref=provision_ref)


def _parse_fact(payload: object, context: str) -> EffectFact:
    _require(isinstance(payload, dict), f"{context}: mỗi fact phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _FACT_KEYS, {"target_doc_id", "effect", "target_scope_level"}, context)
    effect = _nonempty_str(raw["effect"], "effect", context)
    _require(effect in EFFECTS, f"{context}: `effect` không hợp lệ: {effect!r}")
    level = _nonempty_str(raw["target_scope_level"], "target_scope_level", context)
    _require(level in SCOPE_LEVELS, f"{context}: `target_scope_level` không hợp lệ: {level!r}")
    provision_ref = _opt_str(raw.get("target_provision_ref"), "target_provision_ref", context)
    if level != "document":
        _require(
            provision_ref is not None,
            f"{context}: `target_provision_ref` bắt buộc khi target_scope_level khác document",
        )
    effective_on = _date(raw.get("effective_on"), "effective_on", context, allow_none=True)
    history_through = _date(raw.get("history_through"), "history_through", context, allow_none=True)
    locator = _opt_str(raw.get("locator"), "locator", context) or ""
    return EffectFact(
        target_doc_id=_nonempty_str(raw["target_doc_id"], "target_doc_id", context),
        effect=effect,
        target_scope_level=level,
        target_provision_ref=provision_ref,
        locator=locator,
        effective_on=effective_on,  # type: ignore[arg-type]
        history_through=history_through,  # type: ignore[arg-type]
    )


def _parse_evidence(payload: object, context: str) -> EvidenceFixture:
    _require(isinstance(payload, dict), f"{context}: mỗi bằng chứng fixture phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _EVIDENCE_KEYS, {"id", "fixture_path", "evidence_kind"}, context)
    evidence_id = _nonempty_str(raw["id"], "id", context)
    fixture_path = _nonempty_str(raw["fixture_path"], "fixture_path", context)
    evidence_kind = _nonempty_str(raw["evidence_kind"], "evidence_kind", context)
    _require(evidence_kind in EVIDENCE_KINDS, f"{context}: `evidence_kind` không hợp lệ: {evidence_kind!r}")
    source_origin = _opt_str(raw.get("source_origin"), "source_origin", context) or "fetcher"
    facts_raw = raw.get("facts", [])
    _require(isinstance(facts_raw, list), f"{context}: `facts` phải là list")
    facts = tuple(_parse_fact(item, f"{context}.{evidence_id}") for item in facts_raw)  # type: ignore[union-attr]
    synthetic = _bool(raw.get("synthetic", False), "synthetic", context)
    approval_status = _opt_str(raw.get("approval_status"), "approval_status", context) or "pending_user_approval"
    _require(
        approval_status in APPROVAL_STATUSES,
        f"{context}: `approval_status` không hợp lệ: {approval_status!r}",
    )
    return EvidenceFixture(
        id=evidence_id,
        fixture_path=fixture_path,
        evidence_kind=evidence_kind,
        source_origin=source_origin,
        facts=facts,
        synthetic=synthetic,
        approval_status=approval_status,
    )


def _parse_excerpt(payload: object, context: str) -> ExcerptFixture:
    _require(isinstance(payload, dict), f"{context}: mỗi excerpt phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _EXCERPT_KEYS, _EXCERPT_KEYS, context)
    return ExcerptFixture(
        id=_nonempty_str(raw["id"], "id", context),
        source_field=_nonempty_str(raw["source_field"], "source_field", context),
        text=_nonempty_str(raw["text"], "text", context),
        pii_redacted=_bool(raw["pii_redacted"], "pii_redacted", context),
        approved=_bool(raw["approved"], "approved", context),
    )


def _parse_fixtures(payload: object, context: str) -> FixtureRefs:
    _require(isinstance(payload, dict), f"{context}: `fixtures` phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _FIXTURES_KEYS, {"search", "fetch"}, context)
    excerpts_raw = raw.get("excerpts", [])
    _require(isinstance(excerpts_raw, list), f"{context}: `fixtures.excerpts` phải là list")
    markers_raw = raw.get("sensitive_markers", [])
    markers = _str_list(markers_raw, "fixtures.sensitive_markers", context)
    return FixtureRefs(
        search=_nonempty_str(raw["search"], "fixtures.search", context),
        fetch=_nonempty_str(raw["fetch"], "fixtures.fetch", context),
        excerpts=tuple(_parse_excerpt(item, f"{context}.excerpt") for item in excerpts_raw),  # type: ignore[union-attr]
        sensitive_markers=markers,
    )


def _parse_pass_condition(payload: object, context: str) -> dict[str, object]:
    _require(isinstance(payload, dict), f"{context}: `pass_condition` phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _PASS_CONDITION_KEYS, _PASS_CONDITION_KEYS, context)
    condition: dict[str, object] = {}
    for key in sorted(_PASS_CONDITION_KEYS):
        condition[key] = _bool(raw[key], f"pass_condition.{key}", context)
    return condition


def parse_case(payload: object) -> EvalCase:
    _require(isinstance(payload, dict), "mỗi dòng JSONL phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    _check_keys(raw, _CASE_KEYS, _REQUIRED_CASE_KEYS, "ca")

    case_id = _nonempty_str(raw["id"], "id", "ca")
    context = case_id
    group = _nonempty_str(raw["group"], "group", context)
    _require(group in GROUPS, f"{context}: `group` không hợp lệ: {group!r}")
    source_kind = _nonempty_str(raw["source_kind"], "source_kind", context)
    _require(source_kind in SOURCE_KINDS, f"{context}: `source_kind` không hợp lệ: {source_kind!r}")

    expected_verdict = _nonempty_str(raw["expected_verdict"], "expected_verdict", context)
    _require(expected_verdict in VERDICTS, f"{context}: `expected_verdict` không hợp lệ: {expected_verdict!r}")
    expected_action = _nonempty_str(raw["expected_action"], "expected_action", context)
    _require(expected_action in ACTIONS, f"{context}: `expected_action` không hợp lệ: {expected_action!r}")

    feedback_kind = _opt_str(raw.get("feedback_kind"), "feedback_kind", context)
    if feedback_kind is not None:
        _require(feedback_kind in FEEDBACK_KINDS, f"{context}: `feedback_kind` không hợp lệ: {feedback_kind!r}")

    feedback_id_raw = raw.get("feedback_id")
    feedback_id = _int(feedback_id_raw, "feedback_id", context) if feedback_id_raw is not None else None
    rating_raw = raw.get("rating")
    rating = _int(rating_raw, "rating", context) if rating_raw is not None else None
    if rating is not None:
        _require(1 <= rating <= 5, f"{context}: `rating` phải trong 1..5")

    feedback_note = _opt_str(raw.get("feedback_note"), "feedback_note", context)
    feedback_address = _opt_str(raw.get("feedback_address"), "feedback_address", context)

    if source_kind == "feedback":
        _require(feedback_kind is not None, f"{context}: hồ sơ feedback phải có `feedback_kind`")
        _require(feedback_id is not None and feedback_id > 0, f"{context}: hồ sơ feedback phải có `feedback_id`")
        if feedback_kind == "rating":
            _require(rating is not None, f"{context}: phản hồi `rating` phải có `rating`")
            _require(expected_verdict == "triage_only", f"{context}: phản hồi `rating` bắt buộc `triage_only`")
            _require(expected_action == "triage_only", f"{context}: phản hồi `rating` bắt buộc action `triage_only`")
        else:
            _require(rating is None, f"{context}: phản hồi `citation` không được có `rating`")
            _require(expected_verdict != "triage_only", f"{context}: phản hồi `citation` không được `triage_only`")
    else:
        _require(feedback_kind is None, f"{context}: hồ sơ lịch không được có `feedback_kind`")
        _require(feedback_id is None, f"{context}: hồ sơ lịch không được có `feedback_id`")
        _require(rating is None, f"{context}: hồ sơ lịch không được có `rating`")
        _require(expected_verdict != "triage_only", f"{context}: hồ sơ lịch không được `triage_only`")

    check_as_of = _date(raw["check_as_of_date"], "check_as_of_date", context)
    check_timezone = _nonempty_str(raw["check_timezone"], "check_timezone", context)
    _require(check_timezone == CHECK_TIMEZONE, f"{context}: `check_timezone` phải là {CHECK_TIMEZONE}")

    required_ids = _str_list(raw["required_evidence_ids"], "required_evidence_ids", context)
    if expected_verdict != "triage_only":
        _require(bool(required_ids), f"{context}: ca không phải triage_only phải có `required_evidence_ids`")

    forbidden = _str_list(raw["forbidden_conclusions"], "forbidden_conclusions", context)
    _require(bool(forbidden), f"{context}: `forbidden_conclusions` không được rỗng")

    evidence_raw = raw["evidence"]
    _require(isinstance(evidence_raw, list), f"{context}: `evidence` phải là list")
    evidence = tuple(_parse_evidence(item, context) for item in evidence_raw)  # type: ignore[union-attr]
    evidence_ids = [item.id for item in evidence]
    _require(len(evidence_ids) == len(set(evidence_ids)), f"{context}: id bằng chứng fixture bị trùng")
    missing_required = [item for item in required_ids if item not in evidence_ids]
    _require(not missing_required, f"{context}: `required_evidence_ids` không có trong fixture: {missing_required}")

    tags = _str_list(raw.get("tags", []), "tags", context)
    approval_status = _opt_str(raw.get("approval_status"), "approval_status", context) or "pending_user_approval"
    _require(
        approval_status in APPROVAL_STATUSES,
        f"{context}: `approval_status` không hợp lệ: {approval_status!r}",
    )

    return EvalCase(
        id=case_id,
        group=group,
        title=_nonempty_str(raw["title"], "title", context),
        source_kind=source_kind,
        target_scope=_parse_scope(raw["target_scope"], context),
        check_as_of_date=check_as_of,  # type: ignore[arg-type]
        check_timezone=check_timezone,
        required_evidence_ids=required_ids,
        expected_verdict=expected_verdict,
        expected_action=expected_action,
        forbidden_conclusions=forbidden,
        pass_condition=_parse_pass_condition(raw["pass_condition"], context),
        fixtures=_parse_fixtures(raw["fixtures"], context),
        evidence=evidence,
        feedback_kind=feedback_kind,
        feedback_id=feedback_id,
        feedback_address=feedback_address,
        rating=rating,
        feedback_note=feedback_note,
        tags=tags,
        notes=str(raw.get("notes", "")),
        approval_status=approval_status,
    )


def _fixture_file(rel_path: str, fixtures_root: Path, context: str) -> Path:
    relative = Path(rel_path)
    _require(not relative.is_absolute(), f"{context}: đường dẫn fixture phải tương đối: {rel_path!r}")
    _require(".." not in relative.parts, f"{context}: đường dẫn fixture không được chứa '..': {rel_path!r}")
    full_path = (fixtures_root / relative).resolve()
    _require(
        full_path.is_relative_to(fixtures_root.resolve()),
        f"{context}: đường dẫn fixture thoát khỏi thư mục fixtures: {rel_path!r}",
    )
    _require(full_path.is_file(), f"{context}: không tìm thấy fixture: {rel_path!r}")
    return full_path


def validate_cases(
    cases: Sequence[EvalCase], *, fixtures_dir: Path | str | None = None, extended: bool = False
) -> None:
    """Kiểm phân bổ nhóm, kịch bản bắt buộc và đường dẫn fixture."""
    counts = EXTENDED_GROUP_COUNTS if extended else GROUP_COUNTS
    total = sum(counts.values())
    fixtures_root = Path(fixtures_dir) if fixtures_dir else DEFAULT_FIXTURES_DIR
    case_list = list(cases)
    ids = [case.id for case in case_list]
    duplicates = sorted({case_id for case_id in ids if ids.count(case_id) > 1})
    _require(not duplicates, f"id ca đánh giá bị trùng: {duplicates}")
    _require(len(case_list) == total, f"bộ đánh giá phải có đúng {total} ca, hiện có {len(case_list)}")

    for group in GROUPS:
        count = sum(1 for case in case_list if case.group == group)
        _require(
            count == counts[group],
            f"nhóm `{group}` phải có đúng {counts[group]} ca, hiện có {count}",
        )

    feedback_cases = [case for case in case_list if case.group == "feedback_investigation"]
    citations = [case for case in feedback_cases if case.feedback_kind == "citation"]
    ratings = [case for case in feedback_cases if case.feedback_kind == "rating"]
    for kind, rows, expected in (
        ("citation", citations, 27 if extended else 7),
        ("rating", ratings, 8 if extended else 3),
    ):
        _require(len(rows) == expected, f"nhóm phản hồi phải có đúng {expected} ca {kind}, hiện có {len(rows)}")

    for group, required_tags in _REQUIRED_SCENARIO_TAGS.items():
        tags = {tag for case in case_list if case.group == group for tag in case.tags}
        missing_tags = [tag for tag in required_tags if tag not in tags]
        _require(not missing_tags, f"nhóm `{group}` thiếu kịch bản bắt buộc: {missing_tags}")

    for case in case_list:
        context = case.id
        _require(case.check_timezone == CHECK_TIMEZONE, f"{context}: `check_timezone` phải là {CHECK_TIMEZONE}")
        _fixture_file(case.fixtures.search, fixtures_root, f"{context}.fixtures.search")
        _fixture_file(case.fixtures.fetch, fixtures_root, f"{context}.fixtures.fetch")
        for item in case.evidence:
            _fixture_file(item.fixture_path, fixtures_root, f"{context}.evidence[{item.id}]")
            if item.synthetic:
                _require(
                    item.approval_status == "pending_user_approval",
                    f"{context}.evidence[{item.id}]: fixture tổng hợp phải giữ trạng thái chờ duyệt",
                )
        excerpt_ids = [item.id for item in case.fixtures.excerpts]
        _require(len(excerpt_ids) == len(set(excerpt_ids)), f"{context}: id trích đoạn bị trùng")
        for excerpt in case.fixtures.excerpts:
            if not excerpt.approved:
                _require(not excerpt.pii_redacted, f"{context}: trích đoạn chưa duyệt không được đánh dấu đã che PII")


def load_cases(path: Path | str | None = None, *, fixtures_dir: Path | str | None = None) -> tuple[EvalCase, ...]:
    cases_path = Path(path) if path else DEFAULT_CASES_PATH
    cases: list[EvalCase] = []
    with cases_path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except ValueError as exc:
                raise CopilotEvalSchemaError(f"{cases_path}:{line_number}: JSON hỏng: {exc}") from exc
            try:
                cases.append(parse_case(payload))
            except CopilotEvalSchemaError as exc:
                raise CopilotEvalSchemaError(f"{cases_path}:{line_number}: {exc}") from exc
    validate_cases(cases, fixtures_dir=fixtures_dir, extended=cases_path.name == EXTENDED_CASES_PATH.name)
    return tuple(cases)
