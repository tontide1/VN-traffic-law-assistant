"""AI Agent đồng hành 3 chế độ (Companion Orchestrator) — Ticket 10 / ADR-0015 §4.

Bốn nhóm tác vụ đi qua đúng lõi bảo mật dùng chung:
- Đọc & điều hướng: định tuyến nội bộ thuần Python, `$0`, không gọi LLM.
- Hội thoại tự do: `PrivacyGuard` → `CopilotBudgetGuard` (`owner_kind='companion_call'`,
  `max_tokens=800`, `call_kind='companion'`) → LLM; hết ngân sách tự hạ về lệnh nội bộ `$0`.
- Khởi động điều tra: ủy quyền duy nhất cho `CopilotRunManager` (không gọi graph trực tiếp).
- Thao tác chốt: không bao giờ tự thực thi, chỉ trả thẻ `proposed_confirmation`.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traffic_law_chatbot.config import COPILOT_MAX_TOKENS_COMPANION, COPILOT_MODEL_DEFAULT
from traffic_law_chatbot.copilot.admin_tools import AdminCopilotToolbox, format_tool_output
from traffic_law_chatbot.providers.ports import Message, ToolCall

LOGGER = logging.getLogger(__name__)

COMPANION_OWNER_KIND: Literal["companion_call"] = "companion_call"
COMPANION_CALL_KIND = "companion"
REASONING_EFFORT = "low"
MAX_COMPANION_TOOL_ROUNDS = 4
BUDGET_EXHAUSTED_REPLY = (
    "Ngân sách Copilot tháng này đã chạm trần hoặc không thể đặt giữ an toàn. "
    "Tôi chuyển sang chế độ lệnh nội bộ ($0): bạn có thể mở hồ sơ, lọc trace lỗi hoặc xem ngân sách."
)
PRIVACY_BLOCKED_REPLY = (
    "Tin nhắn chứa dữ liệu riêng tư hoặc nội dung chưa được duyệt nên đã bị chặn trước khi gửi ra ngoài. "
    "Vui lòng che thông tin cá nhân trước khi gửi lại cho AI."
)
PRIVACY_UNAVAILABLE_REPLY = (
    "Không thể kiểm tra dữ liệu riêng tư an toàn lúc này nên yêu cầu đã bị chặn. "
    "Bạn vẫn dùng được các lệnh nội bộ ($0)."
)
COMPANION_SYSTEM_PROMPT = (
    "Bạn là AI Copilot trong Web Admin của trợ lý pháp luật giao thông Việt Nam. "
    "Bạn có các công cụ để truy vấn dữ liệu vận hành thật (thống kê tổng quan, trace lỗi, "
    "phản hồi, tài khoản, chi phí/ngân sách, trạng thái kiểm tra văn bản luật, tra cứu corpus), "
    "điều hướng tab trên giao diện, và tạo thẻ xác nhận 1 bấm cho các thao tác ghi "
    "(chạy kiểm tra văn bản luật, cập nhật lịch 30 ngày, khoá/mở khoá tài khoản, đóng phản hồi). "
    "Luôn dùng công cụ để lấy số liệu thật trước khi trả lời; không bịa số liệu; "
    "trả lời ngắn gọn, rõ ràng bằng tiếng Việt; với mọi thao tác ghi luôn dùng công cụ propose_* "
    "để Admin bấm xác nhận."
)


class FeedbackRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["rating", "citation"]
    id: int = Field(gt=0)


class CompanionContext(BaseModel):
    """Ngữ cảnh công khai duy nhất được phép gửi ra ngoài."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    active_tab: Literal["overview", "cases", "feedback", "traces", "accounts", "cost", "settings"] | None = None
    case_id: int | None = Field(default=None, gt=0)
    trace_id: int | None = Field(default=None, gt=0)
    feedback_ref: FeedbackRef | None = None
    doc_id: str | None = Field(default=None, max_length=120)
    reason: str | None = Field(default=None, max_length=80)

    def public_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        for field_name in ("active_tab", "case_id", "trace_id", "doc_id", "reason"):
            value = getattr(self, field_name)
            if value is not None:
                payload[field_name] = value
        if self.feedback_ref is not None:
            payload["feedback_ref"] = {"kind": self.feedback_ref.kind, "id": self.feedback_ref.id}
        return payload


class CompanionMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=2000)
    ui_mode: Literal["docked", "float", "collapsed"] = "docked"
    context: CompanionContext = Field(default_factory=CompanionContext)


class UiAction(BaseModel):
    type: Literal["open_case", "filter_traces", "open_budget", "open_feedback", "navigate"]
    action: str | None = None
    tab: Literal["overview", "cases", "feedback", "traces", "accounts", "cost", "settings"] | None = None
    case_id: int | None = None
    run_id: int | None = None
    feedback_kind: str | None = None
    feedback_id: int | None = None
    filter: dict[str, bool] | None = None

    @model_validator(mode="after")
    def _sync_action(self) -> UiAction:
        if self.action is None:
            self.action = self.type
        return self


class ConfirmationAction(BaseModel):
    action: Literal[
        "approve_case",
        "approve_amendment",
        "close_feedback",
        "close_case",
        "lock_account",
        "unlock_account",
        "run_law_check",
        "update_law_schedule",
    ]
    kind: str
    title: str
    description: str
    impact: str
    method: Literal["POST", "PUT"] = "POST"
    endpoint: str | None = None
    body: dict[str, object] = Field(default_factory=dict)
    payload: dict[str, object] = Field(default_factory=dict)
    case_id: int | None = None
    feedback_kind: str | None = None
    feedback_id: int | None = None
    account_id: int | None = None
    missing_context: list[str] = Field(default_factory=list)


class ProposedConfirmation(BaseModel):
    requires_admin_confirmation: bool = True
    actions: list[ConfirmationAction]
    # Bản sao tiện dụng của thẻ đầu tiên cho client chỉ đọc một thẻ.
    action: str | None = None
    kind: str | None = None
    description: str | None = None
    impact: str | None = None
    method: str | None = None
    endpoint: str | None = None
    case_id: int | None = None
    feedback_kind: str | None = None
    feedback_id: int | None = None
    account_id: int | None = None
    payload: dict[str, object] | None = None


class BudgetSnapshot(BaseModel):
    month: str
    spent_usd: float
    reserved_usd: float
    limit_usd: float = 2.0
    warning_usd: float = 1.6
    remaining_usd: float
    warning_active: bool = False


class CompanionRunInfo(BaseModel):
    case_id: int
    run_id: int | None = None
    status: str | None = None
    engine_mode: str | None = None


class CompanionResponse(BaseModel):
    kind: Literal[
        "ui_action",
        "llm_reply",
        "privacy_blocked",
        "budget_fallback",
        "proposed_confirmation",
        "run_started",
        "local_reply",
        "llm_error",
    ]
    reply: str
    llm_used: bool = False
    cost_usd: float = 0.0
    privacy_blocked: bool = False
    ui_action: UiAction | None = None
    proposed_confirmation: ProposedConfirmation | None = None
    proposed_confirmations: list[ConfirmationAction] = Field(default_factory=list)
    run: CompanionRunInfo | None = None
    budget: BudgetSnapshot | None = None


class CompanionRunBlocked(Exception):
    """Cổng chính sách engine từ chối (HTTP 403), không tạo run/đặt giữ/gọi ngoài."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class CompanionRunConflict(Exception):
    """Đã có run đang chạy (HTTP 409, khóa đơn vụ)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class CompanionPrivacyGuard(Protocol):
    async def assert_companion_message_allowed(
        self,
        message: str,
        *,
        case_id: int | None = None,
        trace_id: int | None = None,
        feedback_ref: tuple[str, int] | None = None,
        extra_questions: Sequence[str] = (),
    ) -> None: ...


class CompanionBudgetGuard(Protocol):
    async def status(self) -> object: ...

    async def reserve_call(
        self,
        *,
        owner_kind: str,
        call_kind: str,
        model: str,
        payload: Mapping[str, object],
        max_tokens: int,
        provider: object | None,
        companion_turn_id: str | None = None,
    ) -> object: ...

    async def mark_dispatched(self, reservation_id: int) -> None: ...

    async def settle(
        self,
        reservation_id: int,
        *,
        actual_cost_usd: float | None = None,
        cost_unknown: bool = False,
        uncertain: bool = False,
    ) -> object: ...


class CompanionLLM(Protocol):
    async def complete_with_tools(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        model: str | None = None,
        reasoning_effort: str = "low",
        max_tokens: int = 2000,
        provider: object | None = None,
    ) -> object: ...


class CompanionRunManager(Protocol):
    async def start_run(
        self,
        *,
        case_id: int,
        engine_mode: Literal["workflow", "agent"] | None,
    ) -> object: ...


def _fold(text: str) -> str:
    """Chuẩn hoá để so khớp lệnh tiếng Việt có/không dấu."""
    lowered = text.casefold().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", lowered)
    stripped = "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip()


def _attr(value: object, name: str, default: object = None) -> object:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _coerce_snapshot(raw: object) -> BudgetSnapshot:
    if isinstance(raw, BudgetSnapshot):
        return raw
    month = _attr(raw, "month", "")
    return BudgetSnapshot(
        month=str(month),
        spent_usd=float(_attr(raw, "spent_usd", 0.0) or 0.0),
        reserved_usd=float(_attr(raw, "reserved_usd", 0.0) or 0.0),
        limit_usd=float(_attr(raw, "limit_usd", 2.0) or 2.0),
        warning_usd=float(_attr(raw, "warning_usd", 1.6) or 1.6),
        remaining_usd=float(_attr(raw, "remaining_usd", 0.0) or 0.0),
        warning_active=bool(_attr(raw, "warning_active", False)),
    )


def _provider_payload(provider: object | None) -> dict[str, object] | None:
    if provider is None:
        return None
    if isinstance(provider, Mapping):
        return dict(provider)
    max_price = getattr(provider, "max_price", None)
    if max_price is None:
        return None
    return {
        "sort": getattr(provider, "sort", "price"),
        "max_price": {
            "prompt": getattr(max_price, "prompt", None),
            "completion": getattr(max_price, "completion", None),
        },
        "allow_fallbacks": getattr(provider, "allow_fallbacks", None),
    }


_CASE_MARKER_RE = re.compile(r"(?:ho so|vu|case)\s*#?\s*(\d+)")
_HASH_ID_RE = re.compile(r"#\s*(\d+)")
_BUDGET_RE = re.compile(r"\b(ngan sach|budget)\b|\bchi phi\s+copilot\b|\bxem chi phi\b")
_TRACE_RE = re.compile(r"\btrace\b|\bnhat ky trace\b")
_TRACE_INTENT_RE = re.compile(r"\b(loi|loc|bat thuong|cham|kiem tra|mo|xem|canh bao)\b")
_FEEDBACK_TARGET_RE = re.compile(r"\b(phan hoi|feedback)\b")
_FEEDBACK_INTENT_RE = re.compile(r"\b(mo|xem|kiem tra|loc|danh sach|tab|dang mo|can xu ly|cho xu ly)\b")
_OPEN_CASE_RE = re.compile(
    r"\b(mo|xem|chuyen|hien thi|open)\b[^.]*\b(ho so|vu|case)\b|\b(mo|xem)\b\s+#\s*\d+"
)
_INVESTIGATE_RE = re.compile(
    r"\b(dieu tra|khoi dong dieu tra|bat dau dieu tra|chay dieu tra|chay vu|investigate)\b"
    r"|\bkiem tra\s+(ho so|vu)\b"
)
_APPROVAL_RE = re.compile(r"\b(duyet|phe duyet|chap thuan)\b")
_NEGATIVE_APPROVAL_RE = re.compile(r"\b(chua|khong|vi sao|tai sao|dung|the nao|bao gio)\b[^.]*\b(duyet|phe duyet)\b")
_AMEND_RE = re.compile(r"\bdinh chinh\b")
_CLOSE_FEEDBACK_RE = re.compile(r"\bdong\s+(phan hoi|feedback)\b")
_CLOSE_CASE_RE = re.compile(r"\bdong\s+(ho so|vu|case)\b|\bket thuc\s+(ho so|vu)\b")
_LOCK_RE = re.compile(r"\b(khoa|mo khoa)\s+tai khoan\b")
_ACCOUNT_ID_RE = re.compile(r"(?:tai khoan|account)\s*#?\s*(\d+)")
_FEEDBACK_ID_RE = re.compile(r"(?:phan hoi|feedback)\s*#?\s*(\d+)")
_WORKFLOW_RE = re.compile(r"\b(workflow|quy trinh co dinh)\b")
_AGENT_RE = re.compile(r"\b(agent|tac nhan)\b")


def _extract_case_id(folded: str) -> int | None:
    marker = _CASE_MARKER_RE.search(folded)
    if marker:
        return int(marker.group(1))
    generic = _HASH_ID_RE.search(folded)
    return int(generic.group(1)) if generic else None


def _is_commit_request(folded: str) -> bool:
    if re.search(r"\b(chua|khong|hay khong|roi a)\b[?!. ]*$", folded):
        return False
    if _AMEND_RE.search(folded):
        return True
    if _APPROVAL_RE.search(folded) and not _NEGATIVE_APPROVAL_RE.search(folded):
        return True
    return bool(
        _CLOSE_FEEDBACK_RE.search(folded)
        or _CLOSE_CASE_RE.search(folded)
        or _LOCK_RE.search(folded)
    )


def _proposed_actions(folded: str, context: CompanionContext, case_id: int | None) -> list[ConfirmationAction]:
    actions: list[ConfirmationAction] = []
    case_missing = ["case_id"] if case_id is None else []
    approve_endpoint = f"/api/admin/copilot/cases/{case_id}/approve" if case_id is not None else None

    if _APPROVAL_RE.search(folded) and not _NEGATIVE_APPROVAL_RE.search(folded):
        title = f"Duyệt phiếu hồ sơ #{case_id}" if case_id is not None else "Duyệt phiếu hồ sơ"
        impact = (
            "Ghi một bản duyệt append-only vào copilot_approvals bằng endpoint chuẩn; "
            "không tự đóng feedback, không sửa corpus hay trace."
        )
        actions.append(
            ConfirmationAction(
                action="approve_case",
                kind="approve_case",
                title=title,
                description=title,
                impact=impact,
                endpoint=approve_endpoint,
                case_id=case_id,
                missing_context=list(case_missing),
            )
        )
    if _AMEND_RE.search(folded):
        title = f"Đính chính phiếu hồ sơ #{case_id}" if case_id is not None else "Đính chính phiếu hồ sơ"
        impact = (
            "Ghi bản duyệt mới trỏ supersedes_approval_id, giữ nguyên bản gốc và bằng chứng; "
            "cần Admin chọn phiếu gốc, căn cứ và lý do trong form."
        )
        actions.append(
            ConfirmationAction(
                action="approve_amendment",
                kind="amend_approval",
                title=title,
                description=title,
                impact=impact,
                endpoint=approve_endpoint,
                case_id=case_id,
                missing_context=list(case_missing),
            )
        )
    if _CLOSE_FEEDBACK_RE.search(folded):
        reference = context.feedback_ref
        missing: list[str]
        if reference is None:
            match = _FEEDBACK_ID_RE.search(folded)
            if match:
                feedback_id = int(match.group(1))
                feedback_kind = None
                missing = ["feedback_ref.kind"]
            else:
                feedback_id = None
                feedback_kind = None
                missing = ["feedback_ref"]
            endpoint = None
        else:
            feedback_kind = reference.kind
            feedback_id = reference.id
            missing = []
            endpoint = f"/api/admin/copilot/feedback/{reference.kind}/{reference.id}/close"
        title = (
            f"Đóng phản hồi {feedback_kind} #{feedback_id}"
            if feedback_kind is not None and feedback_id is not None
            else "Đóng phản hồi"
        )
        impact = (
            "Ghi copilot_feedback_resolutions theo khóa kép (feedback_kind, feedback_id); "
            "không sửa bảng feedback, citation_reports hay traces."
        )
        actions.append(
            ConfirmationAction(
                action="close_feedback",
                kind="close_feedback",
                title=title,
                description=title,
                impact=impact,
                endpoint=endpoint,
                case_id=case_id,
                feedback_kind=feedback_kind,
                feedback_id=feedback_id,
                missing_context=missing,
            )
        )
    if _CLOSE_CASE_RE.search(folded):
        title = f"Đóng hồ sơ #{case_id}" if case_id is not None else "Đóng hồ sơ"
        impact = (
            "Ghi closed_at cho hồ sơ và bắt đầu đồng hồ lưu giữ tạm 90 ngày; "
            "không tự duyệt phiếu hay tự đóng feedback."
        )
        actions.append(
            ConfirmationAction(
                action="close_case",
                kind="close_case",
                title=title,
                description=title,
                impact=impact,
                endpoint=f"/api/admin/copilot/cases/{case_id}/close" if case_id is not None else None,
                case_id=case_id,
                missing_context=list(case_missing),
            )
        )
    if _LOCK_RE.search(folded):
        unlocking = "mo khoa tai khoan" in folded
        account_match = _ACCOUNT_ID_RE.search(folded)
        account_id = int(account_match.group(1)) if account_match else None
        verb = "Mở khóa" if unlocking else "Khóa"
        title = f"{verb} tài khoản" + (f" #{account_id}" if account_id is not None else "")
        impact = (
            "Đổi trạng thái locked của tài khoản qua endpoint quản trị tài khoản; "
            "có hiệu lực với phiên và lượt đăng nhập tiếp theo."
        )
        payload = {"locked": not unlocking}
        actions.append(
            ConfirmationAction(
                action="unlock_account" if unlocking else "lock_account",
                kind="unlock_account" if unlocking else "lock_account",
                title=title,
                description=title,
                impact=impact,
                endpoint=f"/api/admin/accounts/{account_id}/lock" if account_id is not None else None,
                body=dict(payload),
                payload=dict(payload),
                account_id=account_id,
                missing_context=["account_id"] if account_id is None else [],
            )
        )
    return actions


class CompanionOrchestrator:
    """Điều phối Companion bằng định tuyến nội bộ tất định và các port bảo mật dùng chung."""

    def __init__(
        self,
        *,
        privacy: CompanionPrivacyGuard,
        budget: CompanionBudgetGuard,
        run_manager: CompanionRunManager,
        llm: CompanionLLM,
        model: str = COPILOT_MODEL_DEFAULT,
        max_tokens: int = COPILOT_MAX_TOKENS_COMPANION,
        provider: object | None = None,
        admin_toolbox: AdminCopilotToolbox | None = None,
    ) -> None:
        self._privacy = privacy
        self._budget = budget
        self._run_manager = run_manager
        self._llm = llm
        self._model = model
        self._max_tokens = max_tokens
        self._provider = provider
        self._admin_toolbox = admin_toolbox

    async def handle_message(
        self,
        *,
        message: str,
        context: CompanionContext,
        actor_account_id: int,
    ) -> CompanionResponse:
        del actor_account_id  # hành vi ngân sách/điều tra không nhận cờ vượt quyền từ client
        text = message.strip()
        if not text:
            return CompanionResponse(kind="local_reply", reply="Vui lòng nhập yêu cầu cho AI Agent.")
        folded = _fold(text)
        case_id = _extract_case_id(folded) or context.case_id

        if _is_commit_request(folded):
            actions = _proposed_actions(folded, context, case_id)
            missing = any(action.missing_context for action in actions)
            reply = (
                "Thao tác chốt cần Admin tự xác nhận — tôi không tự thực hiện. "
                "Hãy kiểm tra mô tả tác động rồi bấm xác nhận trên thẻ."
            )
            if missing:
                reply += " Một số thẻ còn thiếu ngữ cảnh công khai để dựng endpoint chuẩn."
            first = actions[0] if actions else None
            proposal = ProposedConfirmation(
                actions=actions,
                action=first.action if first is not None else None,
                kind=first.kind if first is not None else None,
                description=first.description if first is not None else None,
                impact=first.impact if first is not None else None,
                method=first.method if first is not None else None,
                endpoint=first.endpoint if first is not None else None,
                case_id=first.case_id if first is not None else None,
                feedback_kind=first.feedback_kind if first is not None else None,
                feedback_id=first.feedback_id if first is not None else None,
                account_id=first.account_id if first is not None else None,
                payload=dict(first.payload) if first is not None else None,
            )
            return CompanionResponse(
                kind="proposed_confirmation",
                reply=reply,
                proposed_confirmation=proposal,
                proposed_confirmations=list(actions),
            )

        local = await self._route_local_action(folded, context, case_id)
        if local is not None:
            return local

        if _INVESTIGATE_RE.search(folded):
            return await self._start_investigation(folded=folded, case_id=case_id)

        return await self._conversation(text=text, context=context, case_id=case_id)

    async def _route_local_action(
        self,
        folded: str,
        context: CompanionContext,
        case_id: int | None,
    ) -> CompanionResponse | None:
        if _BUDGET_RE.search(folded):
            try:
                snapshot = _coerce_snapshot(await self._budget.status())
            except Exception:
                LOGGER.exception("đọc ngân sách Copilot cho Companion thất bại")
                return CompanionResponse(
                    kind="local_reply",
                    reply="Không đọc được ngân sách Copilot lúc này. Vui lòng thử lại sau.",
                )
            warning = (
                f" Đang ở ngưỡng cảnh báo ${snapshot.warning_usd:.2f}." if snapshot.warning_active else ""
            )
            reply = (
                f"Ngân sách Copilot tháng {snapshot.month}: đã dùng ${snapshot.spent_usd:.4f}, "
                f"đang đặt giữ ${snapshot.reserved_usd:.4f} trên trần ${snapshot.limit_usd:.2f} "
                f"(cảnh báo từ ${snapshot.warning_usd:.2f}); còn khả dụng ${snapshot.remaining_usd:.4f}."
                f"{warning} Ngân sách này tách biệt hoàn toàn với Chat."
            )
            return CompanionResponse(
                kind="ui_action",
                reply=reply,
                ui_action=UiAction(type="open_budget", tab="cost"),
                budget=snapshot,
            )

        if _TRACE_RE.search(folded) and _TRACE_INTENT_RE.search(folded):
            return CompanionResponse(
                kind="ui_action",
                reply="Đã chuyển sang tab Trace và lọc các trace lỗi/bất thường.",
                ui_action=UiAction(type="filter_traces", tab="traces", filter={"abnormal_only": True}),
            )

        if _FEEDBACK_TARGET_RE.search(folded) and (
            _FEEDBACK_INTENT_RE.search(folded) or folded in {"feedback", "phan hoi"}
        ):
            reference = context.feedback_ref
            return CompanionResponse(
                kind="ui_action",
                reply="Đã chuyển sang tab Phản hồi và lọc các phản hồi đang mở.",
                ui_action=UiAction(
                    type="open_feedback",
                    tab="feedback",
                    feedback_kind=reference.kind if reference is not None else None,
                    feedback_id=reference.id if reference is not None else None,
                    filter={"open_only": True},
                ),
            )

        if _OPEN_CASE_RE.search(folded):
            if case_id is None:
                return CompanionResponse(
                    kind="local_reply",
                    reply="Bạn muốn mở hồ sơ nào? Hãy nhập số hồ sơ, ví dụ: Mở hồ sơ #128.",
                )
            return CompanionResponse(
                kind="ui_action",
                reply=f"Đã mở hồ sơ #{case_id}.",
                ui_action=UiAction(type="open_case", tab="cases", case_id=case_id),
            )

        return None

    async def _start_investigation(
        self,
        *,
        folded: str,
        case_id: int | None,
    ) -> CompanionResponse:
        if case_id is None:
            return CompanionResponse(
                kind="local_reply",
                reply="Bạn muốn điều tra hồ sơ nào? Hãy nhập số hồ sơ, ví dụ: Điều tra #128.",
            )
        branch: Literal["workflow", "agent"] | None = None
        if _WORKFLOW_RE.search(folded):
            branch = "workflow"
        elif _AGENT_RE.search(folded):
            branch = "agent"

        run = await self._run_manager.start_run(case_id=case_id, engine_mode=branch)
        run_id_raw = _attr(run, "run_id", None)
        if run_id_raw is None:
            run_id_raw = _attr(run, "id", None)
        run_id = int(run_id_raw) if run_id_raw is not None else None
        status = _attr(run, "status", None)
        engine_mode = _attr(run, "engine_mode", None) or branch
        run_info = CompanionRunInfo(
            case_id=case_id,
            run_id=run_id,
            status=str(status) if status is not None else None,
            engine_mode=str(engine_mode) if engine_mode is not None else None,
        )
        return CompanionResponse(
            kind="run_started",
            reply=f"Đã bắt đầu điều tra hồ sơ #{case_id} qua CopilotRunManager.",
            ui_action=UiAction(type="open_case", tab="cases", case_id=case_id, run_id=run_id),
            run=run_info,
        )

    async def _conversation(
        self,
        *,
        text: str,
        context: CompanionContext,
        case_id: int | None,
    ) -> CompanionResponse:
        public_context = context.public_dict()
        messages = self._build_messages(text=text, public_context=public_context)
        guard_text = messages[-1].content
        try:
            await self._privacy.assert_companion_message_allowed(
                guard_text,
                case_id=case_id,
                trace_id=context.trace_id,
                feedback_ref=(context.feedback_ref.kind, context.feedback_ref.id) if context.feedback_ref else None,
            )
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code is not None:
                LOGGER.info("PrivacyGuard chặn tin nhắn Companion: %s", code)
                return CompanionResponse(
                    kind="privacy_blocked",
                    reply=PRIVACY_BLOCKED_REPLY,
                    privacy_blocked=True,
                )
            LOGGER.exception("PrivacyGuard lỗi khi kiểm tra tin nhắn Companion; chặn fail-closed")
            return CompanionResponse(
                kind="privacy_blocked",
                reply=PRIVACY_UNAVAILABLE_REPLY,
                privacy_blocked=True,
            )

        tools = self._admin_toolbox.tool_schemas() if self._admin_toolbox is not None else None
        max_rounds = MAX_COMPANION_TOOL_ROUNDS if tools else 1
        total_cost = 0.0
        collected_ui_action: UiAction | None = None
        collected_confirmations: list[ConfirmationAction] = []
        reply_text = ""

        for round_index in range(max_rounds):
            turn_id = uuid.uuid4().hex
            reserve_payload = self._reserve_payload(messages)
            try:
                grant = await self._budget.reserve_call(
                    owner_kind=COMPANION_OWNER_KIND,
                    call_kind=COMPANION_CALL_KIND,
                    model=self._model,
                    payload=reserve_payload,
                    max_tokens=self._max_tokens,
                    provider=self._provider,
                    companion_turn_id=turn_id,
                )
            except Exception as exc:
                LOGGER.warning("đặt giữ ngân sách Companion thất bại (%s); hạ về lệnh nội bộ", type(exc).__name__)
                if round_index == 0:
                    return CompanionResponse(kind="budget_fallback", reply=BUDGET_EXHAUSTED_REPLY)
                break
            reservation_id = _attr(grant, "reservation_id", None)
            if reservation_id is None:
                LOGGER.warning("CopilotBudgetGuard không trả reservation_id; hạ về lệnh nội bộ")
                if round_index == 0:
                    return CompanionResponse(kind="budget_fallback", reply=BUDGET_EXHAUSTED_REPLY)
                break
            try:
                reservation_key = int(reservation_id)
                reserved_amount = float(_attr(grant, "amount_usd", 0.0) or 0.0)
            except (TypeError, ValueError):
                LOGGER.warning("CopilotBudgetGuard trả grant không hợp lệ; hạ về lệnh nội bộ")
                if round_index == 0:
                    return CompanionResponse(kind="budget_fallback", reply=BUDGET_EXHAUSTED_REPLY)
                break

            # Chuyển reserved -> dispatched trước khi rời tiến trình; nếu không được thì dừng trước HTTP.
            try:
                await self._budget.mark_dispatched(reservation_key)
            except Exception:
                LOGGER.exception("không chuyển được khoản đặt giữ Companion sang dispatched")
                await self._settle_uncertain(reservation_key)
                return CompanionResponse(
                    kind="llm_error",
                    reply=(
                        "Không thể xác nhận trạng thái gửi yêu cầu nên đã dừng trước khi gọi AI. "
                        "Khoản đặt giữ ngân sách đã được quyết toán bảo thủ."
                    ),
                    llm_used=round_index > 0,
                    cost_usd=total_cost + reserved_amount,
                )

            use_tools = tools if (tools and round_index < max_rounds - 1) else None
            try:
                result = await self._llm.complete_with_tools(
                    messages,
                    tools=use_tools,
                    tool_choice="auto" if use_tools else None,
                    model=self._model,
                    reasoning_effort=REASONING_EFFORT,
                    max_tokens=self._max_tokens,
                    provider=self._provider,
                )
            except Exception:
                LOGGER.exception("gọi LLM Companion thất bại; quyết toán bảo thủ khoản đã đặt giữ")
                await self._settle_uncertain(reservation_key)
                return CompanionResponse(
                    kind="llm_error",
                    reply=(
                        "Không gọi được dịch vụ AI lúc này. Khoản đặt giữ ngân sách đã được quyết toán bảo thủ; "
                        "bạn vẫn dùng được các lệnh nội bộ ($0)."
                    ),
                    llm_used=True,
                    cost_usd=total_cost + reserved_amount,
                )

            reply_text = str(_attr(result, "text", "") or "")
            raw_tool_calls = _attr(result, "tool_calls", ()) or ()
            cost_unknown = bool(_attr(result, "cost_unknown", False))
            cost_usd = float(_attr(result, "cost_usd", 0.0) or 0.0)
            actual_cost = reserved_amount if cost_unknown else cost_usd
            total_cost += actual_cost
            try:
                settled = await self._budget.settle(
                    reservation_key,
                    actual_cost_usd=actual_cost,
                    cost_unknown=cost_unknown,
                )
            except Exception:
                LOGGER.exception("quyết toán ngân sách Companion thất bại")
                settled = False
            if settled is False:
                return CompanionResponse(
                    kind="llm_error",
                    reply=(
                        "Đã nhận phản hồi nhưng không quyết toán được ngân sách an toàn nên chưa trả kết quả. "
                        "Vui lòng thử lại hoặc dùng lệnh nội bộ ($0)."
                    ),
                    llm_used=True,
                    cost_usd=total_cost,
                )

            if not raw_tool_calls or self._admin_toolbox is None:
                break

            tool_calls = tuple(tc for tc in raw_tool_calls if isinstance(tc, ToolCall))
            if not tool_calls:
                break
            messages.append(Message(role="assistant", content=reply_text, tool_calls=tool_calls))
            for tc in tool_calls:
                try:
                    outcome = await self._admin_toolbox.execute(tc.name, tc.arguments)
                except Exception as exc:
                    LOGGER.exception("thực thi tool Admin Copilot %s thất bại", tc.name)
                    tool_json = format_tool_output({"error": f"Lỗi khi chạy công cụ {tc.name}: {type(exc).__name__}"})
                else:
                    tool_json = format_tool_output(outcome.output)
                    if outcome.ui_action is not None:
                        collected_ui_action = UiAction(**outcome.ui_action)
                    if outcome.confirmation is not None:
                        collected_confirmations.append(ConfirmationAction(**outcome.confirmation))
                messages.append(
                    Message(
                        role="tool",
                        content=tool_json,
                        tool_call_id=tc.id,
                        name=tc.name,
                    )
                )

        proposal: ProposedConfirmation | None = None
        if collected_confirmations:
            first = collected_confirmations[0]
            proposal = ProposedConfirmation(
                actions=collected_confirmations,
                action=first.action,
                kind=first.kind,
                description=first.description,
                impact=first.impact,
                method=first.method,
                endpoint=first.endpoint,
                case_id=first.case_id,
                feedback_kind=first.feedback_kind,
                feedback_id=first.feedback_id,
                account_id=first.account_id,
                payload=dict(first.payload),
            )

        return CompanionResponse(
            kind="proposed_confirmation" if collected_confirmations else "llm_reply",
            reply=reply_text.strip() or (
                "Tôi đã chuẩn bị thẻ xác nhận bên dưới để bạn duyệt thao tác."
                if collected_confirmations
                else "AI không trả về nội dung."
            ),
            llm_used=True,
            cost_usd=total_cost,
            ui_action=collected_ui_action,
            proposed_confirmation=proposal,
            proposed_confirmations=collected_confirmations,
        )

    async def _settle_uncertain(self, reservation_id: int) -> None:
        try:
            await self._budget.settle(reservation_id, uncertain=True)
        except Exception:
            LOGGER.exception("quyết toán bảo thủ Companion thất bại")

    def _reserve_payload(self, messages: Sequence[Message]) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self._model,
            "messages": [{"role": message.role, "content": message.content} for message in messages],
            "temperature": 0,
            "max_tokens": self._max_tokens,
            "reasoning": {"effort": REASONING_EFFORT},
        }
        provider_payload = _provider_payload(self._provider)
        if provider_payload is not None:
            payload["provider"] = provider_payload
        return payload

    def _build_messages(
        self,
        *,
        text: str,
        public_context: Mapping[str, object],
    ) -> list[Message]:
        context_json = json.dumps(public_context, ensure_ascii=False, sort_keys=True)
        user_content = f"Ngữ cảnh công khai (JSON): {context_json}\n\nTin nhắn Admin: {text}"
        return [
            Message(role="system", content=COMPANION_SYSTEM_PROMPT),
            Message(role="user", content=user_content),
        ]
