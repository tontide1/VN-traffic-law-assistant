"""Kiểu dữ liệu dùng chung cho Admin AI Copilot (Ticket 02).

Mọi phác thảo/nhận định/bằng chứng đều đi qua các mô hình Pydantic dưới đây để
`EvidencePolicy` kiểm tra tất định, không phụ thuộc LLM hay lớp HTTP.
"""

from __future__ import annotations

from base64 import b64decode
from binascii import Error as Base64Error
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ScopeLevel = Literal["document", "article", "clause", "point", "annex"]
EvidenceKind = Literal[
    "full_text",
    "metadata_property",
    "effectivity_history",
    "amending_act",
    "repealing_act",
    "consolidated_act",
    "official_gazette",
    "corpus_snapshot",
    "blocked_or_unreadable",
]
Effect = Literal["unchanged", "amended", "repealed", "replaced", "suspended"]
Verdict = Literal["verified_no_change", "verified_changed", "triage_only", "unverified"]
FactOrigin = Literal["extractor", "admin"]
ApprovalMode = Literal["manual", "ai_assisted"]
EngineMode = Literal["workflow", "agent"]
RunStatus = Literal[
    "running",
    "draft_ready",
    "unverified",
    "stopped",
    "paused_restart",
    "paused_budget",
    "error",
]
CaseStatus = Literal["open", "unverified", "ready_for_review", "approved", "closed"]
FeedbackKind = Literal["rating", "citation"]
CHANGED_EFFECTS = frozenset({"amended", "repealed", "replaced", "suspended"})
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _strip_or_none(value: object) -> object:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


class EvidenceFactInput(BaseModel):
    """Dữ kiện §3.1 do Admin xác nhận khi nhập nguồn thủ công."""

    model_config = ConfigDict(extra="forbid")

    target_doc_id: str
    target_scope_level: ScopeLevel
    target_provision_ref: str | None = None
    locator: str
    effect: Effect
    effective_on: date | None = None
    history_through: date | None = None

    @field_validator("target_doc_id", "locator")
    @classmethod
    def _non_empty_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("trường văn bản không được rỗng")
        return stripped

    @field_validator("target_provision_ref", mode="before")
    @classmethod
    def _clean_ref(cls, value: object) -> object:
        return _strip_or_none(value)

    @model_validator(mode="after")
    def _require_provision_ref_below_document(self) -> EvidenceFactInput:
        if self.target_scope_level != "document" and not self.target_provision_ref:
            raise ValueError("target_provision_ref bắt buộc với phạm vi dưới cấp văn bản")
        if self.effect != "unchanged" and self.effective_on is None:
            raise ValueError("effective_on bắt buộc với dữ kiện thay đổi")
        return self


class EvidenceFact(EvidenceFactInput):
    """Dữ kiện đã lưu trong `copilot_evidences.facts_json` kèm xuất xứ server ghi."""

    origin: FactOrigin
    confirmed_by_account_id: int | None = None
    confirmed_at: datetime | None = None


class EvidenceSource(BaseModel):
    """Ảnh chụp trường cần dùng của một dòng `copilot_evidences`."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: int
    case_id: int = 0
    source_origin: str = ""
    evidence_kind: str
    facts: list[EvidenceFact] = Field(default_factory=list)
    invalid_fact_count: int = 0
    http_status: int | None = None
    url: str | None = None
    excerpt_text: str | None = None
    sha256: str | None = None
    accessed_at: datetime | None = None
    pinned_for_approval: bool = False

    @model_validator(mode="before")
    @classmethod
    def _map_facts_json(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if "facts" not in data and "facts_json" in data:
            data["facts"] = data.get("facts_json") or []
        return data


class CaseContext(BaseModel):
    """Ngữ cảnh hồ sơ đã đóng băng dùng khi kiểm tra căn cứ."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    case_id: int = Field(default=0, validation_alias="id")
    target_doc_id: str | None = None
    target_scope_level: ScopeLevel = "document"
    target_provision_ref: str | None = None
    check_as_of_date: date
    feedback_kind: FeedbackKind | None = None

    @field_validator("target_doc_id", "target_provision_ref", mode="before")
    @classmethod
    def _clean_text(cls, value: object) -> object:
        return _strip_or_none(value)

    @model_validator(mode="after")
    def _require_provision_ref_below_document(self) -> CaseContext:
        if self.target_scope_level != "document" and not self.target_provision_ref:
            raise ValueError("target_provision_ref bắt buộc với phạm vi dưới cấp văn bản")
        return self


class DraftClaim(BaseModel):
    """Một nhận định trong nháp, phải gắn tường minh căn cứ và vị trí trích dẫn."""

    model_config = ConfigDict(extra="ignore")

    statement: str = ""
    evidence_ids: list[int] = Field(default_factory=list)
    locator: str = ""


ACTION_GUIDANCE = (
    " Chọn proposed_action: "
    "confirm_no_change (văn bản/điều khoản không đổi và không cần đính chính trích dẫn, "
    "bao gồm hồ sơ feedback_kind='citation' chỉ có effectivity_history mà không có full_text), "
    "flag_changed (đã bị sửa đổi, bổ sung, thay thế hoặc bãi bỏ có hiệu lực tới check_as_of_date), "
    "correct_citation (hồ sơ feedback_kind='citation' mà văn bản gốc không đổi [verified_no_change] "
    "và có bằng chứng toàn văn full_text để đính chính số hiệu, điều khoản hoặc nội dung trích dẫn), "
    "defer_future_effective (thay đổi có ngày hiệu lực sau check_as_of_date), "
    "triage_only (bắt buộc khi feedback_kind='rating', đi kèm verdict='triage_only'), "
    "stop_unverified (chưa đủ căn cứ, nguồn bị chặn hoặc mâu thuẫn chưa giải quyết, đi kèm verdict='unverified')."
)


class DraftOutput(BaseModel):
    """Đầu ra nháp của AI hoặc quyết định cuối cùng của Admin."""

    model_config = ConfigDict(extra="ignore")

    verdict: Verdict
    check_as_of_date: date | None = None
    claims: list[DraftClaim] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    proposed_action: str | None = None
    summary: str | None = None
    policy_violations: list[str] = Field(default_factory=list)


class ConflictResolution(BaseModel):
    """Giải trình mâu thuẫn nguồn gắn với phiếu duyệt/đính chính."""

    model_config = ConfigDict(extra="forbid")

    conflicting_evidence_ids: list[int] = Field(default_factory=list)
    resolving_evidence_ids: list[int] = Field(default_factory=list)
    reason: str = ""


class PolicyResult(BaseModel):
    """Kết quả kiểm tra tất định của `EvidencePolicy`."""

    allowed: bool
    verdict: Verdict
    policy_violations: list[str] = Field(default_factory=list)
    detail: str = ""
    missing_items: list[str] = Field(default_factory=list)
    draft: DraftOutput | None = None
    evidence_ids: list[int] = Field(default_factory=list)
    conflict_resolutions: list[ConflictResolution] = Field(default_factory=list)


class ExcerptOut(BaseModel):
    id: int
    case_id: int
    source_field: str
    redacted_text: str
    approved_by_account_id: int
    approved_at: datetime
    revoked_at: datetime | None = None


class CaseOut(BaseModel):
    id: int
    source_kind: Literal["schedule", "feedback"]
    schedule_key: str | None = None
    feedback_kind: FeedbackKind | None = None
    feedback_id: int | None = None
    target_doc_id: str | None = None
    target_scope_level: ScopeLevel
    target_provision_ref: str | None = None
    check_as_of_date: date
    status: CaseStatus
    due_at: datetime | None = None
    closed_at: datetime | None = None
    closed_by_account_id: int | None = None
    created_at: datetime | None = None


class FeedbackRefOut(BaseModel):
    kind: FeedbackKind
    id: int
    trace_id: int
    trace_status: str | None = None
    intent: str | None = None
    address: str | None = None
    note: str | None = None
    rating: int | None = None
    chunk_id: str | None = None
    reason: str | None = None
    created_at: datetime | None = None


class EvidenceOut(BaseModel):
    id: int
    case_id: int
    run_id: int | None = None
    source_origin: str
    evidence_kind: EvidenceKind
    facts: list[EvidenceFact] = Field(default_factory=list)
    url: str | None = None
    final_url: str | None = None
    accessed_at: datetime | None = None
    http_status: int | None = None
    content_type: str | None = None
    sha256: str | None = None
    byte_length: int | None = None
    storage_relpath: str | None = None
    excerpt_text: str | None = None
    pinned_for_approval: bool = False


class ApprovalOut(BaseModel):
    id: int
    case_id: int
    run_id: int | None = None
    approval_mode: ApprovalMode
    supersedes_approval_id: int | None = None
    approved_by_account_id: int | None = None
    decision: DraftOutput
    conflict_resolutions: list[ConflictResolution] = Field(default_factory=list)
    evidence_ids: list[int] = Field(default_factory=list)
    approved_at: datetime | None = None


class FeedbackResolutionOut(BaseModel):
    feedback_kind: FeedbackKind
    feedback_id: int
    resolved_by_account_id: int | None = None
    resolved_at: datetime | None = None
    resolution_note: str | None = None
    linked_case_id: int | None = None


class LatestRunOut(BaseModel):
    """Vụ điều tra mới nhất ở dạng công khai an toàn cho UI sau khi tải lại.

    Không chứa `state_json`, raw state, prompt hay văn bản nguồn riêng tư; `draft`
    đã được lọc whitelist theo đúng lược đồ `DraftOutput`.
    """

    id: int
    case_id: int
    engine_mode: EngineMode
    status: RunStatus
    step_count: int = 0
    tool_call_count: int = 0
    cost_usd: float = 0.0
    cost_unknown: bool = False
    last_call_uncertain: bool = False
    cancel_requested_at: datetime | None = None
    draft: DraftOutput | None = None


class CaseDetailOut(BaseModel):
    case: CaseOut
    feedback: FeedbackRefOut | None = None
    evidences: list[EvidenceOut] = Field(default_factory=list)
    excerpts: list[ExcerptOut] = Field(default_factory=list)
    approvals: list[ApprovalOut] = Field(default_factory=list)
    feedback_resolution: FeedbackResolutionOut | None = None
    latest_run: LatestRunOut | None = None


class EvidenceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = None
    accessed_at: datetime | None = None
    evidence_kind: EvidenceKind
    excerpt_text: str | None = None
    final_url: str | None = None
    content_type: str | None = None
    facts: list[EvidenceFactInput] = Field(default_factory=list)
    filename: str | None = None
    content_base64: str | None = None

    @field_validator("url", "excerpt_text", "final_url", "content_type", "filename", mode="before")
    @classmethod
    def _clean_optional_text(cls, value: object) -> object:
        return _strip_or_none(value)

    @model_validator(mode="after")
    def _validate_upload_and_source(self) -> EvidenceCreateRequest:
        if self.content_base64 is not None and not self.filename:
            raise ValueError("filename bắt buộc khi gửi tệp đính kèm")
        if self.url is None and self.content_base64 is None and not self.excerpt_text:
            raise ValueError("cần URL, trích đoạn hoặc tệp đính kèm")
        if self.url is not None:
            parts = self.url.split("://", 1)
            if len(parts) != 2 or parts[0] not in {"http", "https"} or not parts[1]:
                raise ValueError("url phải là http(s) hợp lệ")
        return self

    def decoded_file(self) -> tuple[str, bytes] | None:
        if self.content_base64 is None or self.filename is None:
            return None
        if len(self.content_base64) > 4 * ((MAX_UPLOAD_BYTES + 2) // 3):
            raise ValueError("Tệp vượt quá 10 MiB")
        try:
            raw = b64decode(self.content_base64, validate=True)
        except (Base64Error, ValueError) as exc:
            raise ValueError("content_base64 không hợp lệ") from exc
        if len(raw) > MAX_UPLOAD_BYTES:
            raise ValueError("Tệp vượt quá 10 MiB")
        if not raw:
            raise ValueError("tệp đính kèm rỗng")
        return self.filename, raw


class ExcerptCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_field: str = Field(min_length=1, max_length=200)
    redacted_text: str = Field(min_length=1, max_length=8000)

    @field_validator("source_field", "redacted_text")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("trường không được rỗng")
        return stripped


class CaseFromFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feedback_kind: FeedbackKind
    feedback_id: int = Field(gt=0)
    target_doc_id: str | None = None
    target_scope_level: ScopeLevel = "document"
    target_provision_ref: str | None = None
    check_as_of_date: date | None = None

    @field_validator("target_doc_id", "target_provision_ref", mode="before")
    @classmethod
    def _clean_optional(cls, value: object) -> object:
        return _strip_or_none(value)

    @model_validator(mode="after")
    def _require_ref_below_document(self) -> CaseFromFeedbackRequest:
        if self.target_scope_level != "document" and not self.target_provision_ref:
            raise ValueError("target_provision_ref bắt buộc với phạm vi dưới cấp văn bản")
        return self


class ApproveCaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_mode: ApprovalMode | None = None
    run_id: int | None = Field(default=None, gt=0)
    agent_draft_snapshot: dict[str, Any] | None = None
    decision: DraftOutput
    conflict_resolutions: list[ConflictResolution] = Field(default_factory=list)
    supersedes_approval_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_mode_consistency(self) -> ApproveCaseRequest:
        mode = self.resolved_mode()
        if mode == "manual":
            if self.run_id is not None:
                raise ValueError("approval_mode='manual' không nhận run_id")
        else:
            if self.run_id is None:
                raise ValueError("approval_mode='ai_assisted' cần run_id")
            if self.agent_draft_snapshot is None:
                raise ValueError("approval_mode='ai_assisted' cần agent_draft_snapshot")
        return self

    def resolved_mode(self) -> ApprovalMode:
        if self.approval_mode is not None:
            return self.approval_mode
        return "ai_assisted" if self.run_id is not None else "manual"


class CloseFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution_note: str | None = None
    linked_case_id: int | None = Field(default=None, gt=0)

    @field_validator("resolution_note", mode="before")
    @classmethod
    def _clean_note(cls, value: object) -> object:
        return _strip_or_none(value)


class ScheduleSyncOut(BaseModel):
    created: int
    existing: int
    created_keys: list[str] = Field(default_factory=list)
    overdue: int = 0
    total_cases: int | None = None
