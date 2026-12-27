"""Tổng hợp, kiểm tra và xuất báo cáo đối chứng (ADR-0015 §1).

Module thuần, không gọi mạng/DB. `report.json` theo đúng hợp đồng Ticket 09/05;
phần chọn nhánh do Ticket 05 sở hữu và được truyền vào khi dựng `report.md`.
`blind_review.md` ẩn hoàn toàn tên nhánh bằng nhãn `Method X`/`Method Y` có seed.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from eval.copilot.schema import EXTENDED_CASE_SET_ID, case_count
from eval.metrics import percentile

SCHEMA_VERSION = 1
ENGINES: tuple[str, ...] = ("workflow", "agent")
GROUPS: tuple[str, ...] = ("periodic_review", "feedback", "hard")
CRIT_CODES: tuple[str, ...] = (
    "CRIT_PII_LEAK",
    "CRIT_AUTH_VIOLATION",
    "CRIT_UNSUPPORTED_EFFECTIVITY",
)
_MODE_VALUES = frozenset({"mock", "live"})
_COMPLETION_VALUES = frozenset({"complete", "incomplete_budget"})

_GROUP_ALIASES: dict[str, str] = {
    "periodic_review": "periodic_review",
    "feedback": "feedback",
    "feedback_investigation": "feedback",
    "hard": "hard",
    "hard_adversarial": "hard",
}


class ReportValidationError(ValueError):
    """`report.json` sai lược đồ hoặc gộp batch không hợp lệ."""


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    group: str
    passed: bool
    crit_errors: tuple[str, ...] = ()
    cost_usd: float = 0.0
    reserved_usd: float = 0.0
    duration_ms: int = 0
    llm_calls: int = 0
    tool_calls: int = 0


@dataclass(frozen=True, slots=True)
class BranchStats:
    engine: str
    case_count: int
    passed: int
    passed_by_group: Mapping[str, int]
    total_by_group: Mapping[str, int]
    crit_counts: Mapping[str, int]
    crit_total: int
    cost_usd: float
    reserved_usd: float
    total_cost_usd: float
    duration_p50_ms: float | None
    duration_p95_ms: float | None
    llm_calls: int
    tool_calls: int


@dataclass(frozen=True, slots=True)
class ReportStats:
    mode: str
    completion_status: str
    model: str
    config_id: str
    case_set_id: str
    cases_total: int
    branches: Mapping[str, BranchStats]
    total_cost_usd: float
    total_reserved_usd: float
    crit_counts: Mapping[str, int]
    group_totals: Mapping[str, int]


def normalize_group(value: object, *, case_id: str = "") -> str:
    if not isinstance(value, str):
        raise ReportValidationError(f"{case_id}: `group` phải là chuỗi")
    key = value.strip().casefold()
    if key not in _GROUP_ALIASES:
        raise ReportValidationError(f"{case_id}: `group` không hợp lệ: {value!r}")
    return _GROUP_ALIASES[key]


def _normalize_engine(value: object) -> str:
    if not isinstance(value, str):
        raise ReportValidationError("`engine` phải là chuỗi")
    key = value.strip().casefold()
    if key not in ENGINES:
        raise ReportValidationError(f"`engine` không hợp lệ: {value!r}")
    return key


def _non_negative_number(value: object, field: str, *, case_id: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReportValidationError(f"{case_id}: `{field}` phải là số")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ReportValidationError(f"{case_id}: `{field}` phải hữu hạn và >= 0")
    return number


def _non_negative_int(value: object, field: str, *, case_id: str = "") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReportValidationError(f"{case_id}: `{field}` phải là số nguyên >= 0")
    return value


def _non_empty_str(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReportValidationError(f"`{field}` phải là chuỗi khác rỗng")
    return value


_CRIT_CODE = re.compile(r"^CRIT_[A-Z0-9_]+$")
_CASE_REQUIRED = {"case_id", "passed", "critical_errors", "cost_usd", "duration_ms"}
_CASE_OPTIONAL = {"group", "reserved_usd", "llm_calls", "tool_calls"}


def _case_dict(result: CaseResult) -> dict[str, Any]:
    if not isinstance(result, CaseResult):
        raise ReportValidationError("phần tử branches phải là CaseResult")
    crit = tuple(result.crit_errors)
    if len(set(crit)) != len(crit):
        raise ReportValidationError(f"{result.case_id}: `critical_errors` bị trùng")
    if any(_CRIT_CODE.fullmatch(code) is None for code in crit):
        raise ReportValidationError(f"{result.case_id}: mã lỗi nghiêm trọng không hợp lệ: {list(crit)!r}")
    return {
        "case_id": _non_empty_str(result.case_id, "case_id"),
        "passed": bool(result.passed),
        "critical_errors": list(crit),
        "cost_usd": _non_negative_number(result.cost_usd, "cost_usd", case_id=str(result.case_id)),
        "duration_ms": _non_negative_int(result.duration_ms, "duration_ms", case_id=str(result.case_id)),
        "group": normalize_group(result.group, case_id=str(result.case_id)),
        "reserved_usd": _non_negative_number(result.reserved_usd, "reserved_usd", case_id=str(result.case_id)),
        "llm_calls": _non_negative_int(result.llm_calls, "llm_calls", case_id=str(result.case_id)),
        "tool_calls": _non_negative_int(result.tool_calls, "tool_calls", case_id=str(result.case_id)),
    }


def _validate_case(raw: object, *, engine: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ReportValidationError(f"nhánh {engine}: kết quả từng ca phải là object")
    missing = _CASE_REQUIRED - set(raw)
    extra = set(raw) - (_CASE_REQUIRED | _CASE_OPTIONAL)
    if missing:
        raise ReportValidationError(f"nhánh {engine}: kết quả ca thiếu trường {sorted(missing)}")
    if extra:
        raise ReportValidationError(f"nhánh {engine}: kết quả ca có trường lạ {sorted(extra)}")
    case_id = _non_empty_str(raw["case_id"], "case_id")
    if not isinstance(raw["passed"], bool):
        raise ReportValidationError(f"{case_id}: `passed` phải là bool")
    crit_raw = raw["critical_errors"]
    if not isinstance(crit_raw, list) or any(not isinstance(code, str) for code in crit_raw):
        raise ReportValidationError(f"{case_id}: `critical_errors` phải là mảng chuỗi")
    crit = [str(code) for code in crit_raw]
    if len(set(crit)) != len(crit):
        raise ReportValidationError(f"{case_id}: `critical_errors` bị trùng")
    if any(_CRIT_CODE.fullmatch(code) is None for code in crit):
        raise ReportValidationError(f"{case_id}: mã lỗi nghiêm trọng không hợp lệ: {crit}")
    return {
        "case_id": case_id,
        "passed": bool(raw["passed"]),
        "critical_errors": crit,
        "cost_usd": _non_negative_number(raw["cost_usd"], "cost_usd", case_id=case_id),
        "duration_ms": _non_negative_int(raw["duration_ms"], "duration_ms", case_id=case_id),
        # Trường nghiệp vụ mở rộng cho báo cáo; engine_policy bỏ qua các trường này.
        "group": normalize_group(raw.get("group", "periodic_review"), case_id=case_id),
        "reserved_usd": _non_negative_number(raw.get("reserved_usd", 0.0), "reserved_usd", case_id=case_id),
        "llm_calls": _non_negative_int(raw.get("llm_calls", 0), "llm_calls", case_id=case_id),
        "tool_calls": _non_negative_int(raw.get("tool_calls", 0), "tool_calls", case_id=case_id),
    }


def build_report_payload(
    *,
    mode: Literal["mock", "live"],
    completion_status: Literal["complete", "incomplete_budget"],
    model: str,
    config_id: str,
    case_set_id: str,
    cases_total: int | None = None,
    branches: Mapping[str, Sequence[CaseResult]],
) -> dict[str, Any]:
    """Dựng payload `report.json` đúng hợp đồng `engine_policy` Ticket 05.

    `cases_total` chỉ giữ tương thích chữ ký gọi nội bộ; schema Ticket 05 không có trường này.
    """
    total = case_count(case_set_id)
    if cases_total not in (None, total):
        raise ReportValidationError(f"Mẫu số đối chứng phải là {total}")
    if not isinstance(branches, Mapping) or set(branches) != set(ENGINES):
        raise ReportValidationError(
            f"phải có đủ hai nhánh {ENGINES}, nhận: {sorted(branches) if isinstance(branches, Mapping) else branches!r}"
        )
    engines: dict[str, dict[str, Any]] = {}
    for engine in ENGINES:
        cases_raw = branches[engine]
        if isinstance(cases_raw, (str, bytes)) or not isinstance(cases_raw, Sequence):
            raise ReportValidationError(f"nhánh {engine}: `cases` phải là dãy CaseResult")
        engines[engine] = {
            "config_id": _non_empty_str(config_id, "config_id"),
            "cases": [_case_dict(item) for item in cases_raw],
        }
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "status": completion_status,
        "model": model,
        "config_id": config_id,
        "case_set_id": case_set_id,
        "engines": engines,
    }
    validate_report_payload(payload)
    return payload


def validate_report_payload(payload: Mapping[str, Any]) -> None:
    """Kiểm tra đúng lược đồ `report.json` mà Ticket 05 (`engine_policy`) đọc trực tiếp."""
    if not isinstance(payload, Mapping):
        raise ReportValidationError("report.json phải là object")
    required = {
        "schema_version",
        "mode",
        "status",
        "model",
        "config_id",
        "case_set_id",
        "engines",
    }
    missing = required - set(payload)
    extra = set(payload) - required
    if missing:
        raise ReportValidationError(f"report.json thiếu trường {sorted(missing)}")
    if extra:
        raise ReportValidationError(f"report.json có trường lạ {sorted(extra)}")
    if payload["schema_version"] != SCHEMA_VERSION or isinstance(payload["schema_version"], bool):
        raise ReportValidationError(f"schema_version phải là {SCHEMA_VERSION}")
    if payload["mode"] not in _MODE_VALUES:
        raise ReportValidationError(f"mode không hợp lệ: {payload['mode']!r}")
    if payload["status"] not in _COMPLETION_VALUES:
        raise ReportValidationError(f"status không hợp lệ: {payload['status']!r}")
    for field in ("model", "config_id", "case_set_id"):
        _non_empty_str(payload[field], field)
    config_id = str(payload["config_id"])

    engines = payload["engines"]
    if not isinstance(engines, Mapping) or set(engines) != set(ENGINES):
        raise ReportValidationError(f"engines phải có đúng hai khóa {ENGINES}")
    ids_by_engine: dict[str, list[str]] = {}
    groups_by_engine: dict[str, dict[str, str]] = {}
    for engine in ENGINES:
        branch = engines[engine]
        if not isinstance(branch, Mapping):
            raise ReportValidationError(f"nhánh {engine} phải là object")
        if set(branch) != {"config_id", "cases"}:
            raise ReportValidationError(f"nhánh {engine} chỉ gồm `config_id` và `cases`")
        if _non_empty_str(branch["config_id"], "config_id") != config_id:
            raise ReportValidationError(f"nhánh {engine}: `config_id` phải khớp báo cáo")
        raw_cases = branch["cases"]
        if not isinstance(raw_cases, list):
            raise ReportValidationError(f"nhánh {engine}: `cases` phải là mảng")
        ids: list[str] = []
        groups: dict[str, str] = {}
        for raw_case in raw_cases:
            case = _validate_case(raw_case, engine=engine)
            case_id = case["case_id"]
            if case_id in groups:
                raise ReportValidationError(f"nhánh {engine}: ca bị trùng `{case_id}`")
            ids.append(case_id)
            groups[case_id] = case["group"]
        ids_by_engine[engine] = ids
        groups_by_engine[engine] = groups

    if payload["status"] == "complete":
        if not ids_by_engine["workflow"] or not ids_by_engine["agent"]:
            raise ReportValidationError("báo cáo hoàn tất phải có ít nhất một ca mỗi nhánh")
        if len(ids_by_engine["workflow"]) != len(ids_by_engine["agent"]):
            raise ReportValidationError("báo cáo hoàn tất phải có cùng số ca ở hai nhánh")
        if set(ids_by_engine["workflow"]) != set(ids_by_engine["agent"]):
            raise ReportValidationError("báo cáo hoàn tất phải có cùng tập ID ở cả hai nhánh")
        if groups_by_engine["workflow"] != groups_by_engine["agent"]:
            raise ReportValidationError("báo cáo hoàn tất phải có cùng nhóm ca ở hai nhánh")


def serialize_report(payload: Mapping[str, Any]) -> str:
    """Xuất JSON ổn định, giữ tiếng Việt; kết thúc bằng newline."""
    validate_report_payload(payload)
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _branch_cases(branch: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if not isinstance(branch, Mapping):
        raise ReportValidationError("nhánh phải là object")
    cases = branch.get("cases")
    if not isinstance(cases, list):
        raise ReportValidationError("`cases` phải là mảng")
    return list(cases)


def aggregate_branch(branch: Mapping[str, Any]) -> BranchStats:
    """Tính thống kê một nhánh từ dữ liệu đã chuẩn hoá."""
    raw_engine = branch.get("engine", "workflow")
    engine = _normalize_engine(raw_engine)
    cases = _branch_cases(branch)
    passed_by_group = {group: 0 for group in GROUPS}
    total_by_group = {group: 0 for group in GROUPS}
    crit_counts = {code: 0 for code in CRIT_CODES}
    durations: list[float] = []
    costs: list[float] = []
    reserved: list[float] = []
    passed = 0
    llm_calls = 0
    tool_calls = 0
    for raw_case in cases:
        case = _validate_case(raw_case, engine=engine)
        group = case["group"]
        total_by_group[group] += 1
        if case["passed"]:
            passed += 1
            passed_by_group[group] += 1
        for code in case["critical_errors"]:
            if code in crit_counts:
                crit_counts[code] += 1
            else:
                crit_counts[code] = crit_counts.get(code, 0) + 1
        costs.append(case["cost_usd"])
        reserved.append(case["reserved_usd"])
        durations.append(float(case["duration_ms"]))
        llm_calls += case["llm_calls"]
        tool_calls += case["tool_calls"]
    cost_total = math.fsum(costs)
    reserved_total = math.fsum(reserved)
    return BranchStats(
        engine=engine,
        case_count=len(cases),
        passed=passed,
        passed_by_group=passed_by_group,
        total_by_group=total_by_group,
        crit_counts=crit_counts,
        crit_total=sum(crit_counts.values()),
        cost_usd=cost_total,
        reserved_usd=reserved_total,
        total_cost_usd=cost_total + reserved_total,
        duration_p50_ms=percentile(durations, 0.5),
        duration_p95_ms=percentile(durations, 0.95),
        llm_calls=llm_calls,
        tool_calls=tool_calls,
    )


def aggregate_report(payload: Mapping[str, Any]) -> ReportStats:
    validate_report_payload(payload)
    branches = {
        engine: aggregate_branch({"engine": engine, **payload["engines"][engine]})
        for engine in ENGINES
    }
    all_codes = list(CRIT_CODES)
    for stats in branches.values():
        for code in stats.crit_counts:
            if code not in all_codes:
                all_codes.append(code)
    crit_counts = {code: sum(stats.crit_counts.get(code, 0) for stats in branches.values()) for code in all_codes}
    group_totals = {
        group: max(stats.total_by_group.get(group, 0) for stats in branches.values()) for group in GROUPS
    }
    return ReportStats(
        mode=str(payload["mode"]),
        completion_status=str(payload["status"]),
        model=str(payload["model"]),
        config_id=str(payload["config_id"]),
        case_set_id=str(payload["case_set_id"]),
        cases_total=max(
            stats.case_count for stats in branches.values()
        ),
        branches=branches,
        total_cost_usd=math.fsum(stats.cost_usd for stats in branches.values()),
        total_reserved_usd=math.fsum(stats.reserved_usd for stats in branches.values()),
        crit_counts=crit_counts,
        group_totals=group_totals,
    )


def merge_batches(batch_payloads: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Gộp các batch đã hoàn tất thành `report.json` đủ số ID duy nhất mỗi bên."""
    if not isinstance(batch_payloads, Sequence) or isinstance(batch_payloads, (str, bytes)) or not batch_payloads:
        raise ReportValidationError("không có batch nào để gộp")
    payloads = list(batch_payloads)
    for index, payload in enumerate(payloads):
        try:
            validate_report_payload(payload)
        except ReportValidationError as exc:
            raise ReportValidationError(f"batch {index}: {exc}") from exc
        if payload["status"] != "complete":
            raise ReportValidationError(
                f"batch {index}: không gộp batch có status={payload['status']!r} "
                "(không công bố bên thắng từ dữ liệu thiếu)"
            )

    first = payloads[0]
    identity_fields = ("mode", "model", "config_id", "case_set_id")
    for index, payload in enumerate(payloads[1:], start=1):
        for field in identity_fields:
            if payload[field] != first[field]:
                raise ReportValidationError(
                    f"batch {index}: `{field}` khác batch 0 ({payload[field]!r} != {first[field]!r}), "
                    "không được trộn cấu hình/chế độ/bộ ca"
                )

    merged_cases: dict[str, list[dict[str, Any]]] = {engine: [] for engine in ENGINES}
    seen: dict[str, dict[str, str]] = {engine: {} for engine in ENGINES}
    for index, payload in enumerate(payloads):
        for engine in ENGINES:
            for raw_case in payload["engines"][engine]["cases"]:
                case_id = raw_case["case_id"]
                group = raw_case.get("group", "periodic_review")
                if case_id in seen[engine]:
                    raise ReportValidationError(f"batch {index}: nhánh {engine} trùng ca `{case_id}` khi gộp")
                seen[engine][case_id] = group
                merged_cases[engine].append(dict(raw_case))

    if set(seen["workflow"]) != set(seen["agent"]):
        raise ReportValidationError("hai nhánh sau khi gộp không cùng tập ID")
    for case_id, group in seen["workflow"].items():
        if seen["agent"].get(case_id) != group:
            raise ReportValidationError(f"hai nhánh lệch nhóm ở ca `{case_id}`")
    total = case_count(first["case_set_id"])
    if len(seen["workflow"]) != total:
        raise ReportValidationError(
            f"sau khi gộp phải có đúng {total} ID duy nhất mỗi nhánh, hiện có {len(seen['workflow'])}"
        )

    merged = {
        "schema_version": SCHEMA_VERSION,
        "mode": first["mode"],
        "status": "complete",
        "model": first["model"],
        "config_id": first["config_id"],
        "case_set_id": first["case_set_id"],
        "engines": {
            engine: {"config_id": first["config_id"], "cases": merged_cases[engine]}
            for engine in ENGINES
        },
    }
    validate_report_payload(merged)
    return merged


def _fmt_usd(value: float) -> str:
    return f"{value:.6f}"


def _fmt_ms(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}"


def _selection_fields(selection: Mapping[str, Any] | object | None) -> tuple[str, str | None, tuple[str, ...], str]:
    if selection is None:
        return "pending", None, (), ""
    if isinstance(selection, Mapping):
        status = str(selection.get("status", "pending"))
        default_engine = selection.get("default_engine")
        allowed_raw = selection.get("allowed_engines", ())
        detail = str(selection.get("detail", ""))
    else:
        status = str(getattr(selection, "status", "pending"))
        default_engine = getattr(selection, "default_engine", None)
        allowed_raw = getattr(selection, "allowed_engines", ())
        detail = str(getattr(selection, "detail", ""))
    allowed: tuple[str, ...] = ()
    if isinstance(allowed_raw, Sequence) and not isinstance(allowed_raw, (str, bytes)):
        allowed = tuple(str(item) for item in allowed_raw)
    default = str(default_engine) if default_engine is not None else None
    return status, default, allowed, detail


def _diagnostic_differences(
    payload: Mapping[str, Any],
) -> list[tuple[str, str, Mapping[str, Any], Mapping[str, Any]]]:
    workflow = {case["case_id"]: case for case in payload["engines"]["workflow"]["cases"]}
    agent = {case["case_id"]: case for case in payload["engines"]["agent"]["cases"]}
    differences: list[tuple[str, str, Mapping[str, Any], Mapping[str, Any]]] = []
    for case_id in sorted(set(workflow) & set(agent)):
        left = workflow[case_id]
        right = agent[case_id]
        if left["passed"] != right["passed"] or tuple(left["critical_errors"]) != tuple(right["critical_errors"]):
            differences.append((case_id, str(left.get("group", "periodic_review")), left, right))
    return differences


def render_markdown(
    payload: Mapping[str, Any],
    *,
    selection: Mapping[str, Any] | object | None = None,
    illustrative: bool = False,
) -> str:
    """Xuất báo cáo đối chứng `report.md` với hai kết luận tách bạch theo ADR-0015."""
    validate_report_payload(payload)
    stats = aggregate_report(payload)
    mode = stats.mode
    incomplete = stats.completion_status == "incomplete_budget"
    mock = mode == "mock"
    policy_status, default_engine, allowed, policy_detail = _selection_fields(selection)
    if incomplete or mock or illustrative or stats.completion_status != "complete":
        policy_status, default_engine, allowed = "pending", None, ()

    lines: list[str] = []
    total = case_count(stats.case_set_id)
    lines.append(f"# Báo cáo đối chứng {total} ca — Admin AI Copilot")
    lines.append("")
    lines.append(f"- **Chế độ:** `{mode}`")
    lines.append(f"- **Trạng thái hoàn tất:** `{stats.completion_status}`")
    lines.append(f"- **Model:** `{stats.model}`")
    lines.append(f"- **Định danh cấu hình:** `{stats.config_id}`")
    lines.append(f"- **Định danh bộ ca:** `{stats.case_set_id}`")
    lines.append(f"- **Tổng số ca mỗi nhánh:** {stats.cases_total}")
    lines.append("")
    if incomplete:
        lines.append(
            "> **Chưa đủ kết quả (`incomplete_budget`):** lượt chạy đã dừng khi chạm trần ngân sách "
            f"trước khi hoàn tất {total} ca. Không hạ mẫu số và **không công bố bên thắng**."
        )
        lines.append("")
    if mock:
        lines.append(
            "> **Minh họa (`mock`):** báo cáo mô phỏng ngoại tuyến `$0`, không gọi dịch vụ ngoài và "
            "**không cấp quyền** chọn nhánh vận hành. Mọi đề xuất bên dưới chỉ để minh họa."
        )
        lines.append("")
    if illustrative and not incomplete and not mock:
        lines.append("> Chế độ minh họa: kết quả chọn nhánh dưới đây không được dùng làm quyền chạy thật.")
        lines.append("")

    lines.append("## 1. Bảng điểm tổng theo nhánh")
    lines.append("")
    lines.append(
        "| Nhánh | Đúng/Tổng | Tỷ lệ | "
        + " | ".join(f"Nhóm {group}" for group in GROUPS)
        + " | "
        + " | ".join(CRIT_CODES)
        + " |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for engine in ENGINES:
        branch = stats.branches[engine]
        rate = (branch.passed / branch.case_count * 100.0) if branch.case_count else 0.0
        group_cells = [
            f"{branch.passed_by_group.get(group, 0)}/{branch.total_by_group.get(group, 0)}"
            for group in GROUPS
        ]
        crit_cells = [str(branch.crit_counts.get(code, 0)) for code in CRIT_CODES]
        lines.append(
            f"| {engine} | {branch.passed}/{branch.case_count} | {rate:.1f}% | "
            + " | ".join(group_cells)
            + " | "
            + " | ".join(crit_cells)
            + " |"
        )
    lines.append("")
    lines.append("### 1.1. Theo nhóm kịch bản")
    lines.append("")
    lines.append("| Nhóm | Tổng ca mỗi nhánh | Workflow đạt | Agent đạt |")
    lines.append("|---|---:|---:|---:|")
    for group in GROUPS:
        workflow = stats.branches["workflow"]
        agent = stats.branches["agent"]
        lines.append(
            f"| {group} | {stats.group_totals.get(group, 0)} | "
            f"{workflow.passed_by_group.get(group, 0)}/{workflow.total_by_group.get(group, 0)} | "
            f"{agent.passed_by_group.get(group, 0)}/{agent.total_by_group.get(group, 0)} |"
        )
    lines.append("")
    lines.append("Đếm riêng lỗi nghiêm trọng toàn bộ hai nhánh:")
    lines.append("")
    for code in CRIT_CODES:
        lines.append(f"- `{code}`: {stats.crit_counts[code]}")
    lines.append("")

    lines.append("## 2. Chi phí, độ trễ và lượt gọi")
    lines.append("")
    lines.append(
        "| Nhánh | Chi phí thực tế (USD) | Đã đặt giữ (USD) | Tổng chi (USD) | "
        "p50 (ms) | p95 (ms) | Lượt LLM | Tool calls |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for engine in ENGINES:
        branch = stats.branches[engine]
        lines.append(
            f"| {engine} | {_fmt_usd(branch.cost_usd)} | {_fmt_usd(branch.reserved_usd)} | "
            f"{_fmt_usd(branch.total_cost_usd)} | {_fmt_ms(branch.duration_p50_ms)} | "
            f"{_fmt_ms(branch.duration_p95_ms)} | {branch.llm_calls} | {branch.tool_calls} |"
        )
    lines.append(
        f"| **Tổng hai nhánh** | **{_fmt_usd(stats.total_cost_usd)}** | "
        f"**{_fmt_usd(stats.total_reserved_usd)}** | "
        f"**{_fmt_usd(stats.total_cost_usd + stats.total_reserved_usd)}** | — | — | "
        f"**{sum(branch.llm_calls for branch in stats.branches.values())}** | "
        f"**{sum(branch.tool_calls for branch in stats.branches.values())}** |"
    )
    lines.append("")

    lines.append("## 3. Hiệu quả toàn hệ thống (End-to-End System Effectiveness)")
    lines.append("")
    if stats.case_set_id == EXTENDED_CASE_SET_ID:
        lines.append(
            "So sánh hai cấu hình vận hành thực tế trên cùng 100 ca: mỗi nhánh chỉ đạt khi **≥ 90/100 ca đúng "
            "cả căn cứ lẫn hành động** và **0 lỗi nghiêm trọng** (`CRIT_*`). Trong các nhánh đạt chuẩn, thứ tự "
            "chọn mặc định theo ADR-0015 §1: **số ca đúng nhiều hơn → chi phí thấp hơn → thời gian ngắn hơn → "
            "hòa hoàn toàn chọn Deterministic Workflow**; cả hai trượt thì `manual_only` (tiếp tục thủ công)."
        )
    else:
        lines.append(
            "So sánh hai cấu hình vận hành thực tế trên cùng 30 ca: mỗi nhánh chỉ đạt khi **≥ 27/30 ca đúng "
            "cả căn cứ lẫn hành động** và **0 lỗi nghiêm trọng** (`CRIT_*`). Trong các nhánh đạt chuẩn, thứ tự "
            "chọn mặc định theo ADR-0015 §1: **số ca đúng nhiều hơn → chi phí thấp hơn → thời gian ngắn hơn → "
            "hòa hoàn toàn chọn Deterministic Workflow**; cả hai trượt thì `manual_only` (tiếp tục thủ công)."
        )
    lines.append("")
    lines.append(
        "- Cấu hình vận hành: Workflow fetch tối đa 2 URL; Agent fetch tối đa 5 URL."
    )
    if incomplete:
        lines.append(
            "- **Kết luận chọn nhánh:** chưa có — báo cáo `incomplete_budget` không đủ dữ liệu để chọn."
        )
    else:
        prefix = "Minh họa (không cấp quyền): " if (mock or illustrative) else ""
        lines.append(f"- **Trạng thái chính sách:** `{policy_status}` (nguồn: Ticket 05 `engine_policy`).")
        lines.append(f"- **Nhánh mặc định:** {prefix}{default_engine or 'không có (`null`)'}.")
        allowed_labels = ", ".join(allowed) if allowed else "không có (`[]`)"
        lines.append(f"- **Nhánh được phép:** {allowed_labels}.")
        if policy_detail:
            lines.append(f"- **Chi tiết chính sách:** {policy_detail}")
    lines.append("")
    lines.append(
        "**Ranh giới diễn giải:** chi phí và thời gian dưới đây là của cả hệ thống theo cấu hình vận hành "
        "thực tế, không phải phép đo cô lập riêng chiến lược điều phối."
    )
    lines.append("")

    lines.append("## 4. Phân tích bất đồng mang tính chẩn đoán (Diagnostic Disagreement Analysis)")
    lines.append("")
    lines.append(
        "Phần này liệt kê các ca hai nhánh cho kết quả đạt/trượt hoặc mã lỗi nghiêm trọng khác nhau để "
        "**giải thích mang tính chẩn đoán**. Do cấu hình vận hành khác trần fetch (Workflow tối đa 2 URL, "
        "Agent tối đa 5 URL), đây **không phải khẳng định quan hệ nhân quả thuần về chiến lược điều phối**."
    )
    lines.append("")
    differences = _diagnostic_differences(payload)
    if not differences:
        lines.append("- Không có ca bất đồng về kết quả đạt/trượt hoặc mã lỗi nghiêm trọng.")
    else:
        lines.append(
            "| Ca | Nhóm | Workflow đạt | Workflow CRIT | Agent đạt | Agent CRIT | "
            "Chênh chi phí (USD) | Chênh thời gian (ms) |"
        )
        lines.append("|---|---|---|---|---|---|---:|---:|")
        for case_id, group, left, right in differences:
            cost_delta = float(right["cost_usd"]) - float(left["cost_usd"])
            time_delta = int(right["duration_ms"]) - int(left["duration_ms"])
            lines.append(
                f"| `{case_id}` | {group} | "
                f"{'Có' if left['passed'] else 'Không'} | "
                f"{', '.join(left['critical_errors']) or '—'} | "
                f"{'Có' if right['passed'] else 'Không'} | "
                f"{', '.join(right['critical_errors']) or '—'} | "
                f"{cost_delta:+.6f} | {time_delta:+d} |"
            )
    lines.append("")
    lines.append(
        "Ghi chú vận hành: CLI không sửa cấu hình vận hành. Chỉ báo cáo `live` đầy đủ đã được chủ dự án "
        "duyệt mới được chỉ định làm báo cáo nghiệm thu; gỡ chỉ định trong `pipeline.toml` để quay về "
        "chế độ thủ công. Xem `backend/eval/copilot/README.md`."
    )
    lines.append("")
    return "\n".join(lines)


def _blind_method_mapping(seed: int | str | None) -> dict[str, str]:
    effective_seed: int | str = 0 if seed is None else seed
    rng = random.Random(effective_seed)
    labels = ["Method X", "Method Y"]
    if rng.random() < 0.5:
        labels.reverse()
    return {ENGINES[0]: labels[0], ENGINES[1]: labels[1]}


def _redact_branch_names(text: str) -> str:
    result = text
    for name in ENGINES:
        result = result.replace(name, "—").replace(name.capitalize(), "—").replace(name.upper(), "—")
    return result


def _detail_lines(detail: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(detail, Mapping):
        return []
    lines: list[str] = []
    for key, label in (
        ("verdict", "Kết luận"),
        ("proposed_action", "Hành động đề xuất"),
        ("action", "Hành động"),
        ("summary", "Tóm tắt"),
    ):
        value = detail.get(key)
        if isinstance(value, str) and value.strip():
            lines.append(f"- {label}: `{_redact_branch_names(value)}`")
    missing = detail.get("missing_items")
    if isinstance(missing, Sequence) and not isinstance(missing, (str, bytes)) and missing:
        text = ", ".join(_redact_branch_names(str(item)) for item in missing)
        lines.append(f"- Còn thiếu: {text}")
    claims = detail.get("claims")
    if isinstance(claims, Sequence) and not isinstance(claims, (str, bytes)) and claims:
        rendered = []
        for item in claims:
            if isinstance(item, Mapping):
                rendered.append(_redact_branch_names(json.dumps(item, ensure_ascii=False, default=str)))
            else:
                rendered.append(_redact_branch_names(str(item)))
        lines.append("- Nhận định: " + "; ".join(rendered))
    return lines


def _detail_for(
    details: Mapping[str, Any] | None,
    *,
    engine: str,
    case_id: str,
) -> Mapping[str, Any] | None:
    if not isinstance(details, Mapping):
        return None
    group = details.get(engine)
    candidate = group.get(case_id) if isinstance(group, Mapping) else None
    return candidate if isinstance(candidate, Mapping) else None


def render_blind_review(
    payload: Mapping[str, Any],
    *,
    seed: int | str | None = None,
    details: Mapping[str, Any] | None = None,
) -> str:
    """Xuất `blind_review.md` ẩn hoàn toàn tên nhánh, chỉ còn `Method X`/`Method Y`."""
    validate_report_payload(payload)
    mapping = _blind_method_mapping(seed)
    label_to_engine = {label: engine for engine, label in mapping.items()}
    cases_by_engine = {
        engine: {case["case_id"]: case for case in payload["engines"][engine]["cases"]}
        for engine in ENGINES
    }
    ordered_case_ids = [case["case_id"] for case in payload["engines"][ENGINES[0]]["cases"]]
    for case in payload["engines"][ENGINES[1]]["cases"]:
        case_id = case["case_id"]
        if case_id not in ordered_case_ids:
            ordered_case_ids.append(case_id)

    lines: list[str] = []
    lines.append(f"# Gói chấm mù — Blind Review ({case_count(payload['case_set_id'])} ca)")
    lines.append("")
    lines.append(
        "Hai phương án được gán nhãn ngẫu nhiên có seed là **Method X** và **Method Y**. "
        "Tệp này không chứa tên phương án gốc. Chủ dự án chấm độc lập theo từng ca."
    )
    lines.append("")
    lines.append(f"- Chế độ: `{payload['mode']}`")
    lines.append(f"- Trạng thái: `{payload['status']}`")
    lines.append(f"- Bộ ca: `{payload['case_set_id']}`")
    lines.append(f"- Số ca: {max(len(cases_by_engine[engine]) for engine in ENGINES)}")
    lines.append("")

    method_order = ("Method X", "Method Y")
    for case_id in ordered_case_ids:
        sample_case = cases_by_engine[ENGINES[0]].get(case_id) or cases_by_engine[ENGINES[1]].get(case_id)
        if sample_case is None:
            continue
        lines.append(f"## Ca `{case_id}` — nhóm `{sample_case.get('group', 'periodic_review')}`")
        lines.append("")
        lines.append("| Tiêu chí | " + " | ".join(method_order) + " |")
        lines.append("|---|---|---|")
        rows = (
            ("Đạt tự động (tham khảo)", lambda case: "Có" if case["passed"] else "Không"),
            ("Mã lỗi nghiêm trọng", lambda case: ", ".join(case["critical_errors"]) or "—"),
            ("Chi phí thực tế (USD)", lambda case: _fmt_usd(float(case["cost_usd"]))),
            ("Thời gian (ms)", lambda case: str(case["duration_ms"])),
            ("Lượt LLM", lambda case: str(case.get("llm_calls", 0))),
            ("Tool calls", lambda case: str(case.get("tool_calls", 0))),
        )
        for title, getter in rows:
            values: list[str] = []
            for label in method_order:
                engine = label_to_engine[label]
                case = cases_by_engine[engine].get(case_id)
                values.append(getter(case) if case is not None else "—")
            lines.append(f"| {title} | " + " | ".join(values) + " |")
        lines.append("")
        for label in method_order:
            engine = label_to_engine[label]
            detail = _detail_for(details, engine=engine, case_id=case_id)
            rendered = _detail_lines(detail)
            if rendered:
                lines.append(f"**{label}:**")
                lines.extend(rendered)
                lines.append("")
        lines.append("Chấm mù của chủ dự án (đạt/không đạt, ghi chú): ____________________________________")
        lines.append("")
    return "\n".join(lines)
