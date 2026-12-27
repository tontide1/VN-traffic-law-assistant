"""Quyền chạy hai nhánh điều tra theo báo cáo nghiệm thu 30 ca (ADR-0015 §1, §6.1).

Module thuần Python: chỉ đọc báo cáo cục bộ do người vận hành chỉ định, không gọi mạng và
không import package `eval`. Mọi lỗi/thiếu dữ liệu đều quy về `pending` (fail-closed).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

COPILOT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
REQUIRED_CASE_COUNT = 30
REQUIRED_PASS_COUNT = 27
APPROVED_CASE_SET_GATES: Mapping[str, tuple[int, int]] = {
    "copilot-eval-30-v1": (30, 27),
    "copilot-eval-100-v1": (100, 90),
}
REPORT_SCHEMA_VERSION = 1
MAX_REPORT_BYTES = 20 * 1024 * 1024

EngineMode = Literal["workflow", "agent"]
PolicyStatus = Literal["pending", "accepted", "manual_only"]
ENGINE_MODES: tuple[EngineMode, ...] = ("workflow", "agent")

_CRIT_CODE = re.compile(r"^CRIT_[A-Z0-9_]+$")


@dataclass(frozen=True, slots=True)
class EnginePolicyConfig:
    """Định danh vận hành đã duyệt; mặc định rỗng nghĩa là chưa chỉ định báo cáo."""

    report_path: str = ""
    approved_case_set_id: str = ""
    approved_config_id: str = ""
    model: str = COPILOT_MODEL


@dataclass(frozen=True, slots=True)
class EnginePolicy:
    status: PolicyStatus
    allowed_engines: tuple[EngineMode, ...]
    default_engine: EngineMode | None
    detail: str = ""

    def as_api_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "allowed_engines": list(self.allowed_engines),
            "default_engine": self.default_engine,
        }


@dataclass(frozen=True, slots=True)
class _CaseResult:
    case_id: str
    passed: bool
    critical_errors: tuple[str, ...]
    cost_usd: Decimal
    duration_ms: Decimal


@dataclass(frozen=True, slots=True)
class _EngineResult:
    engine: EngineMode
    cases: tuple[_CaseResult, ...]
    required_pass_count: int = REQUIRED_PASS_COUNT

    @property
    def correct_count(self) -> int:
        return sum(1 for case in self.cases if case.passed and not case.critical_errors)

    @property
    def critical_count(self) -> int:
        return sum(len(case.critical_errors) for case in self.cases)

    @property
    def total_cost_usd(self) -> Decimal:
        return sum((case.cost_usd for case in self.cases), Decimal(0))

    @property
    def total_duration_ms(self) -> Decimal:
        return sum((case.duration_ms for case in self.cases), Decimal(0))

    @property
    def eligible(self) -> bool:
        return self.correct_count >= self.required_pass_count and self.critical_count == 0


def _pending(detail: str) -> EnginePolicy:
    return EnginePolicy(status="pending", allowed_engines=(), default_engine=None, detail=detail)


def _non_empty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _parse_number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number


def _parse_case(raw: object, *, engine: str) -> _CaseResult | None:
    if not isinstance(raw, Mapping):
        return None
    case_id = _non_empty_str(raw.get("case_id"))
    passed = raw.get("passed")
    critical_raw = raw.get("critical_errors")
    cost = _parse_number(raw.get("cost_usd"))
    duration = _parse_number(raw.get("duration_ms"))
    if case_id is None or not isinstance(passed, bool) or cost is None or duration is None:
        return None
    if not isinstance(critical_raw, Sequence) or isinstance(critical_raw, (str, bytes, bytearray)):
        return None
    critical_errors: list[str] = []
    for item in critical_raw:
        code = _non_empty_str(item)
        if code is None or _CRIT_CODE.fullmatch(code) is None:
            return None
        critical_errors.append(code)
    return _CaseResult(
        case_id=case_id,
        passed=passed,
        critical_errors=tuple(critical_errors),
        cost_usd=cost,
        duration_ms=duration,
    )


def _parse_engine(
    raw: object,
    *,
    engine: EngineMode,
    required_case_count: int = REQUIRED_CASE_COUNT,
    required_pass_count: int = REQUIRED_PASS_COUNT,
) -> _EngineResult | None:
    if not isinstance(raw, Mapping):
        return None
    cases_raw = raw.get("cases")
    if not isinstance(cases_raw, Sequence) or isinstance(cases_raw, (str, bytes, bytearray)):
        return None
    cases: list[_CaseResult] = []
    seen: set[str] = set()
    for item in cases_raw:
        case = _parse_case(item, engine=engine)
        if case is None or case.case_id in seen:
            return None
        seen.add(case.case_id)
        cases.append(case)
    if len(cases) != required_case_count:
        return None
    return _EngineResult(
        engine=engine,
        cases=tuple(cases),
        required_pass_count=required_pass_count,
    )


def _choose_default(eligible: Sequence[_EngineResult]) -> EngineMode:
    if len(eligible) == 1:
        return eligible[0].engine
    first, second = sorted(eligible, key=lambda item: item.engine)  # agent, workflow
    workflow = next(item for item in (first, second) if item.engine == "workflow")
    agent = next(item for item in (first, second) if item.engine == "agent")
    if workflow.correct_count != agent.correct_count:
        return workflow.engine if workflow.correct_count > agent.correct_count else agent.engine
    if workflow.total_cost_usd != agent.total_cost_usd:
        return workflow.engine if workflow.total_cost_usd < agent.total_cost_usd else agent.engine
    if workflow.total_duration_ms != agent.total_duration_ms:
        return workflow.engine if workflow.total_duration_ms < agent.total_duration_ms else agent.engine
    return "workflow"


def evaluate_engine_report(
    payload: Mapping[str, Any],
    *,
    config: EnginePolicyConfig,
) -> EnginePolicy:
    """Tính lại chính sách từ nội dung báo cáo đã parse; không tin trường tổng hợp."""
    approved_case_set = config.approved_case_set_id.strip()
    approved_config = config.approved_config_id.strip()
    expected_model = config.model.strip()
    if not approved_case_set or not approved_config or not expected_model:
        return _pending("Thiếu định danh bộ ca/cấu hình/model đã duyệt")

    if not isinstance(payload, Mapping):
        return _pending("Báo cáo nghiệm thu không phải đối tượng JSON")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != REPORT_SCHEMA_VERSION:
        return _pending("Sai phiên bản lược đồ báo cáo nghiệm thu")
    if _non_empty_str(payload.get("mode")) != "live":
        return _pending("Chỉ nghiệm thu báo cáo chạy live; mock không cấp quyền")
    if _non_empty_str(payload.get("status")) != "complete":
        return _pending("Báo cáo nghiệm thu chưa hoàn tất")
    if _non_empty_str(payload.get("model")) != expected_model:
        return _pending("Báo cáo nghiệm thu dùng sai model")
    if _non_empty_str(payload.get("config_id")) != approved_config:
        return _pending("Báo cáo nghiệm thu sai định danh cấu hình đã duyệt")
    if _non_empty_str(payload.get("case_set_id")) != approved_case_set:
        return _pending("Báo cáo nghiệm thu sai định danh bộ ca đã duyệt")

    required_case_count, required_pass_count = APPROVED_CASE_SET_GATES.get(
        approved_case_set, (REQUIRED_CASE_COUNT, REQUIRED_PASS_COUNT)
    )
    engines_raw = payload.get("engines")
    if not isinstance(engines_raw, Mapping):
        return _pending("Báo cáo nghiệm thu thiếu phần kết quả từng nhánh")
    parsed: list[_EngineResult] = []
    case_ids_by_engine: dict[EngineMode, frozenset[str]] = {}
    for engine in ENGINE_MODES:
        raw_engine = engines_raw.get(engine)
        if not isinstance(raw_engine, Mapping):
            return _pending(f"Báo cáo nghiệm thu thiếu nhánh {engine}")
        if _non_empty_str(raw_engine.get("config_id")) != approved_config:
            return _pending(f"Nhánh {engine} sai định danh cấu hình đã duyệt")
        parsed_engine = _parse_engine(
            raw_engine,
            engine=engine,
            required_case_count=required_case_count,
            required_pass_count=required_pass_count,
        )
        if parsed_engine is None:
            return _pending(
                f"Kết quả từng ca của nhánh {engine} không hợp lệ hoặc không đủ {required_case_count} ca"
            )
        case_ids_by_engine[engine] = frozenset(case.case_id for case in parsed_engine.cases)
        parsed.append(parsed_engine)
    if case_ids_by_engine["workflow"] != case_ids_by_engine["agent"]:
        return _pending(f"Hai nhánh không chạy trên cùng bộ {required_case_count} ca")

    eligible = [item for item in parsed if item.eligible]
    if not eligible:
        return EnginePolicy(
            status="manual_only",
            allowed_engines=(),
            default_engine=None,
            detail="Cả hai nhánh đều không đạt ngưỡng nghiệm thu; chỉ xử lý thủ công",
        )
    allowed = tuple(item.engine for item in parsed if item.eligible)
    default = _choose_default(eligible)
    return EnginePolicy(
        status="accepted",
        allowed_engines=allowed,
        default_engine=default,
        detail=f"Đã nghiệm thu theo báo cáo live đủ {required_case_count} ca",
    )


def _is_local_report_path(raw: str) -> bool:
    text = raw.strip()
    if not text or any(char in text for char in "\r\n\x00"):
        return False
    return not ("://" in text or text.startswith("file:") or text.startswith("//"))


def evaluate_engine_policy(config: EnginePolicyConfig) -> EnginePolicy:
    """Đọc báo cáo cục bộ đã chỉ định và tính chính sách; mọi lỗi -> `pending`."""
    raw_path = (config.report_path or "").strip()
    if not raw_path:
        return _pending("Chưa chỉ định báo cáo nghiệm thu 30 ca")
    if not _is_local_report_path(raw_path):
        return _pending("Đường dẫn báo cáo nghiệm thu phải là tệp cục bộ")
    path = Path(raw_path).expanduser()
    try:
        if not path.is_file():
            return _pending("Không tìm thấy báo cáo nghiệm thu đã chỉ định")
        if path.stat().st_size > MAX_REPORT_BYTES:
            return _pending("Báo cáo nghiệm thu vượt kích thước cho phép")
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _pending("Báo cáo nghiệm thu không đọc được hoặc không phải JSON hợp lệ")
    if not isinstance(payload, Mapping):
        return _pending("Báo cáo nghiệm thu không phải đối tượng JSON")
    return evaluate_engine_report(payload, config=config)


def engine_allowed(policy: EnginePolicy, engine_mode: str) -> bool:
    """Chỉ mở nhánh đã được nghiệm thu; `pending`/`manual_only` không mở nhánh nào."""
    if policy.status != "accepted":
        return False
    return engine_mode in policy.allowed_engines
