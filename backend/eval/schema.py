"""Lược đồ Golden Set P7 và bộ nạp có kiểm tra nghiêm ngặt.

Một dòng JSONL = một ca đánh giá. Nhãn (`gold_chunk_ids`, `gold_provision_ids`) đối chiếu
trực tiếp với `corpus_v2` đã ghim; ground truth **không** lấy từ output chatbot. Nhãn
`provision_id`/`chunk_id` chỉ được kiểm với corpus trong `eval.validate_golden` (cần DB) —
module này chỉ kiểm cấu trúc và bất biến nội tại để chạy được khi không có DB.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

GoldenGroup = Literal[
    "so_hieu_vbhn",
    "muc_phat",
    "nhieu_luot",
    "ood",
    "bay_bai_bo",
    "bay_sua_doi",
    "hieu_luc",
    "quy_dinh_chung",
]

GROUPS: tuple[GoldenGroup, ...] = (
    "so_hieu_vbhn",
    "muc_phat",
    "nhieu_luot",
    "ood",
    "bay_bai_bo",
    "bay_sua_doi",
    "hieu_luc",
    "quy_dinh_chung",
)

# Thời điểm pháp lý cố định của bộ đánh giá: sau mốc đóng băng corpus (06/10/2026) và trước
# mốc hiệu lực tương lai gần nhất trong corpus (01/07/2027).
LEGAL_AS_OF = "2026-12-01"

ExpectedStatus = Literal["answer", "answer_warning", "refusal", "xa_giao", "any"]
EvidenceExpectation = Literal["chunks", "metadata_only"]

DEFAULT_GOLDEN_PATH = Path(__file__).resolve().parent / "golden_set.jsonl"

_CASE_KEYS = {
    "id",
    "group",
    "turns",
    "expected",
    "retrieval_queries",
    "legal_as_of",
    "needs_human_review",
    "amendment_scope_reviewed",
    "notes",
}
_EXPECTED_KEYS = {
    "status",
    "abstain",
    "evidence",
    "answer_points",
    "gold_chunk_ids",
    "gold_provision_ids",
    "forbidden_cited_chunk_ids",
    "forbidden_answer_substrings",
    "allows_repealed_citation",
}


class GoldenSetError(ValueError):
    """Golden Set sai lược đồ hoặc sai bất biến; harness phải dừng, không chấm điểm."""


@dataclass(frozen=True, slots=True)
class Expected:
    status: ExpectedStatus
    abstain: bool
    evidence: EvidenceExpectation
    answer_points: tuple[str, ...] = ()
    gold_chunk_ids: tuple[str, ...] = ()
    gold_provision_ids: tuple[str, ...] = ()
    forbidden_cited_chunk_ids: tuple[str, ...] = ()
    forbidden_answer_substrings: tuple[str, ...] = ()
    allows_repealed_citation: bool = False


@dataclass(frozen=True, slots=True)
class GoldenCase:
    id: str
    group: GoldenGroup
    turns: tuple[str, ...]
    expected: Expected
    retrieval_queries: tuple[str, ...] = ()
    legal_as_of: str = LEGAL_AS_OF
    needs_human_review: bool = False
    # Đã đối chiếu bản gốc: văn bản sửa đổi không đổi nội dung mà gold chunk dùng để trả lời.
    amendment_scope_reviewed: bool = False
    notes: str = ""

    @property
    def question(self) -> str:
        """Câu hỏi của lượt cuối — lượt mà metric/ground truth gắn vào."""
        return self.turns[-1]

    @property
    def is_answerable(self) -> bool:
        return not self.expected.abstain

    @property
    def queries(self) -> tuple[str, ...]:
        return self.retrieval_queries or (self.question,)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GoldenSetError(message)


def _str_list(raw: object, field: str, case_id: str) -> tuple[str, ...]:
    _require(isinstance(raw, list), f"{case_id}: `{field}` phải là list")
    values: list[str] = []
    for item in raw:  # type: ignore[union-attr]
        _require(isinstance(item, str) and item.strip(), f"{case_id}: `{field}` chứa phần tử rỗng/không phải str")
        values.append(item)
    _require(len(values) == len(set(values)), f"{case_id}: `{field}` có phần tử trùng")
    return tuple(values)


def parse_case(payload: object) -> GoldenCase:
    _require(isinstance(payload, dict), "mỗi dòng JSONL phải là object")
    raw: dict[str, object] = payload  # type: ignore[assignment]
    extra = set(raw) - _CASE_KEYS
    missing = (
        _CASE_KEYS
        - set(raw)
        - {
            "retrieval_queries",
            "needs_human_review",
            "amendment_scope_reviewed",
            "notes",
        }
    )
    _require(not extra, f"trường lạ ở ca: {sorted(extra)}")
    _require(not missing, f"thiếu trường ở ca: {sorted(missing)}")

    case_id = raw["id"]
    _require(isinstance(case_id, str) and case_id.strip(), "`id` phải là chuỗi khác rỗng")
    group = raw["group"]
    _require(group in GROUPS, f"{case_id}: `group` không hợp lệ: {group!r}")

    turns = _str_list(raw["turns"], "turns", case_id)
    _require(bool(turns), f"{case_id}: `turns` rỗng")
    if group == "nhieu_luot":
        _require(len(turns) >= 2, f"{case_id}: nhóm `nhieu_luot` phải có >= 2 lượt người hỏi")
    else:
        _require(len(turns) == 1, f"{case_id}: ngoài nhóm `nhieu_luot` chỉ được có đúng 1 lượt")

    legal_as_of = raw.get("legal_as_of", LEGAL_AS_OF)
    _require(legal_as_of == LEGAL_AS_OF, f"{case_id}: `legal_as_of` phải là {LEGAL_AS_OF}")
    date.fromisoformat(str(legal_as_of))

    expected_raw = raw["expected"]
    _require(isinstance(expected_raw, dict), f"{case_id}: `expected` phải là object")
    expected: dict[str, object] = expected_raw  # type: ignore[assignment]
    extra_expected = set(expected) - _EXPECTED_KEYS
    missing_expected = {"status", "abstain", "evidence"} - set(expected)
    _require(not extra_expected, f"{case_id}: `expected` có trường lạ: {sorted(extra_expected)}")
    _require(not missing_expected, f"{case_id}: `expected` thiếu: {sorted(missing_expected)}")

    status = expected["status"]
    _require(
        status in {"answer", "answer_warning", "refusal", "xa_giao", "any"},
        f"{case_id}: `expected.status` không hợp lệ: {status!r}",
    )
    abstain = expected["abstain"]
    _require(isinstance(abstain, bool), f"{case_id}: `expected.abstain` phải là bool")
    evidence = expected["evidence"]
    _require(evidence in {"chunks", "metadata_only"}, f"{case_id}: `expected.evidence` không hợp lệ: {evidence!r}")
    allows_repealed = expected.get("allows_repealed_citation", False)
    _require(isinstance(allows_repealed, bool), f"{case_id}: `allows_repealed_citation` phải là bool")

    answer_points = _str_list(expected.get("answer_points", []), "expected.answer_points", case_id)
    gold_chunks = _str_list(expected.get("gold_chunk_ids", []), "expected.gold_chunk_ids", case_id)
    gold_provisions = _str_list(expected.get("gold_provision_ids", []), "expected.gold_provision_ids", case_id)
    forbidden_cited = _str_list(
        expected.get("forbidden_cited_chunk_ids", []), "expected.forbidden_cited_chunk_ids", case_id
    )
    forbidden_text = _str_list(
        expected.get("forbidden_answer_substrings", []), "expected.forbidden_answer_substrings", case_id
    )

    if abstain:
        _require(status in {"refusal", "xa_giao"}, f"{case_id}: ca abstain phải có status `refusal`/`xa_giao`")
        _require(not gold_chunks, f"{case_id}: ca abstain không được có `gold_chunk_ids`")
        _require(not answer_points, f"{case_id}: ca abstain không được có `answer_points`")
    else:
        _require(status in {"answer", "answer_warning", "any"}, f"{case_id}: ca trả lời phải có status trả lời")
        _require(bool(answer_points), f"{case_id}: ca trả lời phải có `answer_points` cho giám khảo")
        if evidence == "chunks":
            _require(bool(gold_chunks), f"{case_id}: `evidence=chunks` phải có `gold_chunk_ids`")
        else:
            _require(not gold_chunks, f"{case_id}: `evidence=metadata_only` không được có `gold_chunk_ids`")

    _require(
        not (set(gold_chunks) & set(forbidden_cited)),
        f"{case_id}: chunk vừa là gold vừa bị cấm trích",
    )
    if allows_repealed:
        _require(bool(gold_chunks), f"{case_id}: tra cứu lịch sử phải nêu đích danh chunk bãi bỏ làm gold")

    return GoldenCase(
        id=str(case_id),
        group=group,
        turns=turns,
        expected=Expected(
            status=status,
            abstain=abstain,
            evidence=evidence,
            answer_points=answer_points,
            gold_chunk_ids=gold_chunks,
            gold_provision_ids=gold_provisions,
            forbidden_cited_chunk_ids=forbidden_cited,
            forbidden_answer_substrings=forbidden_text,
            allows_repealed_citation=allows_repealed,
        ),
        retrieval_queries=_str_list(raw.get("retrieval_queries", []), "retrieval_queries", case_id),
        legal_as_of=str(legal_as_of),
        needs_human_review=bool(raw.get("needs_human_review", False)),
        amendment_scope_reviewed=bool(raw.get("amendment_scope_reviewed", False)),
        notes=str(raw.get("notes", "")),
    )


def validate_cases(cases: list[GoldenCase] | tuple[GoldenCase, ...]) -> None:
    """Bất biến toàn bộ: id duy nhất, mọi nhóm có mặt, nhóm bẫy bắt buộc được phủ."""
    ids = [case.id for case in cases]
    duplicates = sorted({case_id for case_id in ids if ids.count(case_id) > 1})
    _require(not duplicates, f"id Golden Set trùng: {duplicates}")
    _require(len(cases) >= 100, f"Golden Set phải có >= 100 ca, hiện có {len(cases)}")

    present = {case.group for case in cases}
    missing = [group for group in GROUPS if group not in present]
    _require(not missing, f"Golden Set thiếu nhóm: {missing}")

    ood = [case for case in cases if case.group == "ood"]
    _require(all(case.expected.abstain for case in ood), "mọi ca nhóm `ood` phải `abstain`")
    non_ood = [case for case in cases if case.group != "ood"]
    _require(all(case.is_answerable for case in non_ood), "ca ngoài nhóm `ood` không được `abstain`")

    _require(
        any(case.expected.allows_repealed_citation for case in cases),
        "thiếu ca tra cứu lịch sử đích danh điều khoản đã bãi bỏ",
    )


def load_golden_set(path: Path | str | None = None) -> tuple[GoldenCase, ...]:
    golden_path = Path(path) if path else DEFAULT_GOLDEN_PATH
    cases: list[GoldenCase] = []
    with golden_path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except ValueError as exc:
                raise GoldenSetError(f"{golden_path}:{line_number}: JSON hỏng: {exc}") from exc
            try:
                cases.append(parse_case(payload))
            except GoldenSetError as exc:
                raise GoldenSetError(f"{golden_path}:{line_number}: {exc}") from exc
    validate_cases(cases)
    return tuple(cases)
