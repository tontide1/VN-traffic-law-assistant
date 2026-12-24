"""Router vận hành thủ công `/api/admin/copilot/*` (Ticket 02, kiến trúc §5).

Mọi `GET` dùng `require_admin`; mọi `POST` dùng `require_admin_write` (Origin/Referer +
`X-Requested-With: XMLHttpRequest`). Luồng thủ công hoạt động không cần AI/run.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row

from traffic_law_chatbot.api.admin_deps import require_admin, require_admin_write
from traffic_law_chatbot.copilot.evidence_policy import evaluate_approval
from traffic_law_chatbot.copilot.schedule import HCM, export_register_csv, local_date, sync_schedule
from traffic_law_chatbot.copilot.types import (
    ApprovalOut,
    ApproveCaseRequest,
    CaseContext,
    CaseDetailOut,
    CaseFromFeedbackRequest,
    CaseOut,
    CloseFeedbackRequest,
    ConflictResolution,
    DraftOutput,
    EvidenceCreateRequest,
    EvidenceFact,
    EvidenceOut,
    EvidenceSource,
    ExcerptCreateRequest,
    ExcerptOut,
    FeedbackKind,
    FeedbackRefOut,
    FeedbackResolutionOut,
    LatestRunOut,
    ScheduleSyncOut,
)
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.copilot_case_reads import LatestRunRecord, get_latest_run_for_case
from traffic_law_chatbot.db.copilot_cases import (
    CaseRecord,
    add_approved_excerpt,
    close_case,
    close_feedback,
    get_case,
    get_feedback_resolution,
    list_cases,
    list_excerpts,
    open_case_from_feedback,
    revoke_excerpt,
)
from traffic_law_chatbot.db.copilot_evidence import (
    ApprovalCaseMismatch,
    ApprovalNotFound,
    ApprovalRecord,
    EvidenceNotInCase,
    EvidenceRecord,
    EvidenceStorageError,
    add_evidence,
    list_approval_evidence_ids,
    list_approvals,
    list_evidences,
    record_approval,
)

router = APIRouter(prefix="/api/admin/copilot", tags=["admin-copilot"])

CASE_NOT_FOUND_DETAIL = "Không tìm thấy hồ sơ"
CASE_CLOSED_DETAIL = "Hồ sơ đã đóng, không thể thay đổi"
FEEDBACK_NOT_FOUND_DETAIL = "Không tìm thấy phản hồi"
EXCERPT_NOT_FOUND_DETAIL = "Không tìm thấy trích đoạn"
APPROVAL_NOT_FOUND_DETAIL = "Không tìm thấy phiếu cần đính chính"
APPROVAL_CASE_MISMATCH_DETAIL = "Phiếu cần đính chính thuộc hồ sơ khác"
EVIDENCE_NOT_IN_CASE_DETAIL = "Bằng chứng không thuộc hồ sơ này"
EVIDENCE_STORAGE_DETAIL = "Không thể lưu tệp bằng chứng"
INVALID_FILTER_DETAIL = "Bộ lọc không hợp lệ"
VALID_SOURCE_KINDS = frozenset({"schedule", "feedback"})
VALID_STATUSES = frozenset({"open", "unverified", "ready_for_review", "approved", "closed"})
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_VALID_RUN_VERDICTS = frozenset({"verified_no_change", "verified_changed", "triage_only", "unverified"})
_SAFE_RUN_DRAFT_KEYS = frozenset(
    {
        "verdict",
        "check_as_of_date",
        "claims",
        "missing_items",
        "proposed_action",
        "summary",
        "policy_violations",
    }
)


def _safe_optional_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _safe_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _safe_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _safe_run_draft(raw: object) -> DraftOutput | None:
    """Chỉ giữ whitelist trường DraftOutput công khai; bỏ prompt/raw/private fields."""
    if not isinstance(raw, Mapping) or not any(key in raw for key in _SAFE_RUN_DRAFT_KEYS):
        return None
    verdict_raw = raw.get("verdict")
    verdict: Any = (
        verdict_raw
        if isinstance(verdict_raw, str) and verdict_raw in _VALID_RUN_VERDICTS
        else "unverified"
    )
    claims: list[dict[str, Any]] = []
    raw_claims = raw.get("claims")
    if isinstance(raw_claims, list):
        for item in raw_claims:
            if not isinstance(item, Mapping):
                continue
            raw_ids = item.get("evidence_ids")
            evidence_ids = (
                [eid for eid in raw_ids if isinstance(eid, int) and not isinstance(eid, bool)]
                if isinstance(raw_ids, list)
                else []
            )
            claims.append(
                {
                    "statement": _safe_text(item.get("statement")),
                    "evidence_ids": evidence_ids,
                    "locator": _safe_text(item.get("locator")),
                }
            )
    return DraftOutput(
        verdict=verdict,
        check_as_of_date=_safe_optional_date(raw.get("check_as_of_date")),
        claims=claims,
        missing_items=_safe_str_list(raw.get("missing_items")),
        proposed_action=_safe_text(raw.get("proposed_action")),
        summary=_safe_text(raw.get("summary")),
        policy_violations=_safe_str_list(raw.get("policy_violations")),
    )


def _latest_run_out(record: LatestRunRecord) -> LatestRunOut:
    return LatestRunOut(
        id=record.id,
        case_id=record.case_id,
        engine_mode=record.engine_mode,
        status=record.status,
        step_count=record.step_count,
        tool_call_count=record.tool_call_count,
        cost_usd=float(record.cost_usd or 0),
        cost_unknown=record.cost_unknown,
        last_call_uncertain=record.last_call_uncertain,
        cancel_requested_at=record.cancel_requested_at,
        draft=_safe_run_draft(record.draft_json),
    )


def _now_aware(value: datetime | None, *, clock_now: datetime, naive_tz: Any = HCM) -> datetime:
    if value is None:
        return clock_now
    if value.tzinfo is None:
        return value.replace(tzinfo=naive_tz).astimezone(UTC)
    return value


def _case_out(record: CaseRecord) -> CaseOut:
    return CaseOut(
        id=record.id,
        source_kind=record.source_kind,
        schedule_key=record.schedule_key,
        feedback_kind=record.feedback_kind,
        feedback_id=record.feedback_id,
        target_doc_id=record.target_doc_id,
        target_scope_level=record.target_scope_level,
        target_provision_ref=record.target_provision_ref,
        check_as_of_date=record.check_as_of_date,
        status=record.status,
        due_at=record.due_at,
        closed_at=record.closed_at,
        closed_by_account_id=record.closed_by_account_id,
        created_at=record.created_at,
    )


def _excerpt_out(record: Any) -> ExcerptOut:
    return ExcerptOut(
        id=record.id,
        case_id=record.case_id,
        source_field=record.source_field,
        redacted_text=record.redacted_text,
        approved_by_account_id=record.approved_by_account_id,
        approved_at=record.approved_at,
        revoked_at=record.revoked_at,
    )


def _resolution_out(record: Any) -> FeedbackResolutionOut:
    return FeedbackResolutionOut(
        feedback_kind=record.feedback_kind,
        feedback_id=record.feedback_id,
        resolved_by_account_id=record.resolved_by_account_id,
        resolved_at=record.resolved_at,
        resolution_note=record.resolution_note,
        linked_case_id=record.linked_case_id,
    )


def _parse_facts(raw_facts: Any) -> list[EvidenceFact]:
    parsed: list[EvidenceFact] = []
    if not isinstance(raw_facts, list):
        return parsed
    for item in raw_facts:
        try:
            parsed.append(item if isinstance(item, EvidenceFact) else EvidenceFact.model_validate(item))
        except Exception:
            continue
    return parsed


def _evidence_out(record: EvidenceRecord) -> EvidenceOut:
    return EvidenceOut(
        id=record.id,
        case_id=record.case_id,
        run_id=record.run_id,
        source_origin=record.source_origin,
        evidence_kind=record.evidence_kind,
        facts=_parse_facts(record.facts_json),
        url=record.url,
        final_url=record.final_url,
        accessed_at=record.accessed_at,
        http_status=record.http_status,
        content_type=record.content_type,
        sha256=record.sha256,
        byte_length=record.byte_length,
        storage_relpath=record.storage_relpath,
        excerpt_text=record.excerpt_text,
        pinned_for_approval=record.pinned_for_approval,
    )


def _decision_and_resolutions(record: ApprovalRecord) -> tuple[DraftOutput, list[ConflictResolution]]:
    final = record.final_decision_json if isinstance(record.final_decision_json, dict) else {}
    nested = final.get("decision")
    decision_data: dict[str, Any]
    if isinstance(nested, dict):
        decision_data = nested
    else:
        keys = (
            "verdict",
            "check_as_of_date",
            "claims",
            "missing_items",
            "proposed_action",
            "summary",
            "policy_violations",
        )
        decision_data = {key: final[key] for key in keys if key in final}
    if "verdict" not in decision_data:
        decision_data["verdict"] = record.decision
    try:
        decision = DraftOutput.model_validate(decision_data)
    except Exception:
        decision = DraftOutput(verdict="unverified", missing_items=[])
    raw_resolutions = final.get("conflict_resolutions", [])
    resolutions: list[ConflictResolution] = []
    if isinstance(raw_resolutions, list):
        for item in raw_resolutions:
            try:
                resolutions.append(
                    item if isinstance(item, ConflictResolution) else ConflictResolution.model_validate(item)
                )
            except Exception:
                continue
    return decision, resolutions


async def _approval_out(pool: Any, record: ApprovalRecord) -> ApprovalOut:
    decision, resolutions = _decision_and_resolutions(record)
    evidence_ids = await list_approval_evidence_ids(pool, record.id)
    return ApprovalOut(
        id=record.id,
        case_id=record.case_id,
        run_id=record.run_id,
        approval_mode=record.approval_mode,
        supersedes_approval_id=record.supersedes_approval_id,
        approved_by_account_id=record.approved_by_account_id,
        decision=decision,
        conflict_resolutions=resolutions,
        evidence_ids=evidence_ids,
        approved_at=record.approved_at,
    )


async def _load_feedback_ref(pool: Any, kind: str, feedback_id: int) -> FeedbackRefOut | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        if kind == "rating":
            await cur.execute(
                """
                SELECT f.id AS id, f.trace_id AS trace_id, f.rating AS rating, f.note AS note,
                       f.created_at AS created_at, t.status AS trace_status, t.intent AS intent
                FROM feedback AS f
                JOIN traces AS t ON t.id = f.trace_id
                WHERE f.id = %s
                """,
                (feedback_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            return FeedbackRefOut(
                kind="rating",
                id=int(row["id"]),
                trace_id=int(row["trace_id"]),
                trace_status=row["trace_status"],
                intent=row["intent"],
                address=None,
                note=row["note"],
                rating=row["rating"],
                created_at=row["created_at"],
            )
        await cur.execute(
            """
            SELECT c.id AS id, c.trace_id AS trace_id, c.chunk_id AS chunk_id, c.reason AS reason,
                   c.note AS note, c.created_at AS created_at, t.status AS trace_status, t.intent AS intent
            FROM citation_reports AS c
            JOIN traces AS t ON t.id = c.trace_id
            WHERE c.id = %s
            """,
            (feedback_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return FeedbackRefOut(
        kind="citation",
        id=int(row["id"]),
        trace_id=int(row["trace_id"]),
        trace_status=row["trace_status"],
        intent=row["intent"],
        address=None,
        note=row["note"],
        chunk_id=row["chunk_id"],
        reason=row["reason"],
        created_at=row["created_at"],
    )


async def _chunk_doc_id(pool: Any, chunk_id: str | None) -> str | None:
    if not chunk_id:
        return None
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT doc_id FROM chunks WHERE chunk_id = %s", (chunk_id,))
        row = await cur.fetchone()
    return str(row[0]) if row and row[0] else None


async def _case_or_404(pool: Any, case_id: int) -> CaseRecord:
    record = await get_case(pool, case_id)
    if record is None:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND_DETAIL)
    return record


async def _mutable_case_or_404(pool: Any, case_id: int) -> CaseRecord:
    record = await _case_or_404(pool, case_id)
    if record.status == "closed":
        raise HTTPException(status_code=409, detail=CASE_CLOSED_DETAIL)
    return record


@router.get("/cases", response_model=list[CaseOut])
async def list_cases_endpoint(
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
    source_kind: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    due_before: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
    offset: Annotated[int, Query()] = 0,
) -> list[CaseOut]:
    if source_kind is not None and source_kind not in VALID_SOURCE_KINDS:
        raise HTTPException(status_code=400, detail=f"{INVALID_FILTER_DETAIL}: source_kind")
    if status is not None and status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"{INVALID_FILTER_DETAIL}: status")
    clamped_limit = max(1, min(MAX_LIMIT, limit))
    clamped_offset = max(0, offset)
    due_limit = None
    if due_before is not None:
        due_limit = _now_aware(due_before, clock_now=request.app.state.clock.now()).astimezone(UTC)
    records = await list_cases(
        request.app.state.db_pool,
        source_kind=source_kind,
        status=status,
        due_on_or_before=due_limit,
        limit=clamped_limit,
        offset=clamped_offset,
    )
    return [_case_out(record) for record in records]


@router.post("/cases/from-feedback", response_model=CaseOut)
async def create_case_from_feedback(
    payload: CaseFromFeedbackRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> CaseOut:
    del actor
    pool = request.app.state.db_pool
    feedback = await _load_feedback_ref(pool, payload.feedback_kind, payload.feedback_id)
    if feedback is None:
        raise HTTPException(status_code=404, detail=FEEDBACK_NOT_FOUND_DETAIL)
    target_doc_id = payload.target_doc_id
    if target_doc_id is None and payload.feedback_kind == "citation":
        target_doc_id = await _chunk_doc_id(pool, feedback.chunk_id)
    check_date = payload.check_as_of_date or local_date(request.app.state.clock.now())
    record, _created = await open_case_from_feedback(
        pool,
        feedback_kind=payload.feedback_kind,
        feedback_id=payload.feedback_id,
        target_doc_id=target_doc_id,
        target_scope_level=payload.target_scope_level,
        target_provision_ref=payload.target_provision_ref,
        check_as_of_date=check_date,
    )
    return _case_out(record)


@router.get("/cases/{case_id}", response_model=CaseDetailOut)
async def get_case_detail(
    case_id: int,
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
) -> CaseDetailOut:
    pool = request.app.state.db_pool
    record = await _case_or_404(pool, case_id)
    evidences = await list_evidences(pool, case_id)
    excerpts = await list_excerpts(pool, case_id=case_id, include_revoked=True)
    approvals = await list_approvals(pool, case_id)
    feedback: FeedbackRefOut | None = None
    resolution = None
    if record.feedback_kind is not None and record.feedback_id is not None:
        feedback = await _load_feedback_ref(pool, record.feedback_kind, record.feedback_id)
        resolution = await get_feedback_resolution(
            pool, feedback_kind=record.feedback_kind, feedback_id=record.feedback_id
        )
    approval_outs = [await _approval_out(pool, approval) for approval in approvals]
    latest_run = await get_latest_run_for_case(pool, case_id=case_id)
    return CaseDetailOut(
        case=_case_out(record),
        feedback=feedback,
        evidences=[_evidence_out(evidence) for evidence in evidences],
        excerpts=[_excerpt_out(excerpt) for excerpt in excerpts],
        approvals=approval_outs,
        feedback_resolution=_resolution_out(resolution) if resolution is not None else None,
        latest_run=_latest_run_out(latest_run) if latest_run is not None else None,
    )


@router.post("/cases/{case_id}/excerpts", response_model=ExcerptOut)
async def create_excerpt(
    case_id: int,
    payload: ExcerptCreateRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> ExcerptOut:
    pool = request.app.state.db_pool
    await _mutable_case_or_404(pool, case_id)
    record = await add_approved_excerpt(
        pool,
        case_id=case_id,
        source_field=payload.source_field,
        redacted_text=payload.redacted_text,
        approved_by_account_id=actor.id,
        approved_at=request.app.state.clock.now(),
    )
    return _excerpt_out(record)


@router.post("/cases/{case_id}/excerpts/{excerpt_id}/revoke", response_model=ExcerptOut)
async def revoke_excerpt_endpoint(
    case_id: int,
    excerpt_id: int,
    request: Request,
    _account: Annotated[Account, Depends(require_admin_write)],
) -> ExcerptOut:
    pool = request.app.state.db_pool
    await _mutable_case_or_404(pool, case_id)
    record = await revoke_excerpt(
        pool,
        case_id=case_id,
        excerpt_id=excerpt_id,
        revoked_at=request.app.state.clock.now(),
    )
    if record is None:
        raise HTTPException(status_code=404, detail=EXCERPT_NOT_FOUND_DETAIL)
    return _excerpt_out(record)


def _file_extension(filename: str) -> str:
    suffix = Path(filename).suffix.lstrip(".").lower()
    if 1 <= len(suffix) <= 16 and suffix.isalnum():
        return suffix
    return "bin"


@router.post("/cases/{case_id}/evidence", response_model=EvidenceOut)
async def create_evidence(
    case_id: int,
    payload: EvidenceCreateRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> EvidenceOut:
    pool = request.app.state.db_pool
    await _mutable_case_or_404(pool, case_id)
    now = request.app.state.clock.now()
    facts_payload: list[dict[str, Any]] = []
    for fact in payload.facts:
        model = EvidenceFact(
            **fact.model_dump(),
            origin="admin",
            confirmed_by_account_id=actor.id,
            confirmed_at=now,
        )
        facts_payload.append(model.model_dump(mode="json"))
    accessed_at = _now_aware(payload.accessed_at, clock_now=now)
    try:
        uploaded = payload.decoded_file()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        if uploaded is not None:
            filename, raw = uploaded
            record = await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind=payload.evidence_kind,
                facts=facts_payload,
                url=payload.url,
                final_url=payload.final_url or payload.url,
                accessed_at=accessed_at,
                content_type=payload.content_type,
                content=raw,
                extension=_file_extension(filename),
                excerpt_text=payload.excerpt_text,
                facts_confirmed_by_account_id=actor.id,
                facts_confirmed_at=now,
            )
        else:
            record = await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind=payload.evidence_kind,
                facts=facts_payload,
                url=payload.url,
                final_url=payload.final_url or payload.url,
                accessed_at=accessed_at,
                content_type=payload.content_type,
                excerpt_text=payload.excerpt_text,
                facts_confirmed_by_account_id=actor.id,
                facts_confirmed_at=now,
            )
    except EvidenceStorageError as exc:
        raise HTTPException(status_code=503, detail=EVIDENCE_STORAGE_DETAIL) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _evidence_out(record)


@router.post("/cases/{case_id}/approve", response_model=ApprovalOut)
async def approve_case(
    case_id: int,
    payload: ApproveCaseRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> ApprovalOut | JSONResponse:
    pool = request.app.state.db_pool
    case_record = await _mutable_case_or_404(pool, case_id)
    evidence_records = await list_evidences(pool, case_id)
    case_context = CaseContext(
        case_id=case_record.id,
        target_doc_id=case_record.target_doc_id or "",
        target_scope_level=case_record.target_scope_level,
        target_provision_ref=case_record.target_provision_ref,
        check_as_of_date=case_record.check_as_of_date,
        feedback_kind=case_record.feedback_kind,
    )
    evidences: list[EvidenceSource | EvidenceRecord] = list(evidence_records)
    result = evaluate_approval(
        payload.decision,
        case=case_context,
        evidences=evidences,
        conflict_resolutions=payload.conflict_resolutions,
        feedback_kind=case_record.feedback_kind,
    )
    if not result.allowed:
        detail = result.detail.strip() or "Kết luận chưa đủ căn cứ để duyệt. Vui lòng bổ sung bằng chứng."
        return JSONResponse(
            status_code=422,
            content={"detail": detail, "policy_violations": result.policy_violations},
        )
    decision_model = result.draft or payload.decision
    decision_dump = decision_model.model_dump(mode="json")
    decision_dump["policy_violations"] = []
    used_facts: list[dict[str, Any]] = []
    evidence_id_set = set(result.evidence_ids)
    for evidence in evidence_records:
        if evidence.id not in evidence_id_set:
            continue
        used_facts.append(
            {
                "evidence_id": evidence.id,
                "evidence_kind": evidence.evidence_kind,
                "url": evidence.url,
                "sha256": evidence.sha256,
                "facts": evidence.facts_json,
            }
        )
    final_decision: dict[str, Any] = {
        **decision_dump,
        "conflict_resolutions": [resolution.model_dump(mode="json") for resolution in result.conflict_resolutions],
        "evidence_ids": result.evidence_ids,
        "used_facts": used_facts,
    }
    mode = payload.resolved_mode()
    try:
        approval = await record_approval(
            pool,
            case_id=case_id,
            approved_by_account_id=actor.id,
            decision=decision_model.verdict,
            final_decision=final_decision,
            evidence_ids=result.evidence_ids,
            approval_mode=mode,
            run_id=payload.run_id,
            agent_draft_snapshot=payload.agent_draft_snapshot,
            supersedes_approval_id=payload.supersedes_approval_id,
            approved_at=request.app.state.clock.now(),
        )
    except ApprovalNotFound as exc:
        raise HTTPException(status_code=404, detail=APPROVAL_NOT_FOUND_DETAIL) from exc
    except ApprovalCaseMismatch as exc:
        raise HTTPException(status_code=422, detail=APPROVAL_CASE_MISMATCH_DETAIL) from exc
    except EvidenceNotInCase as exc:
        raise HTTPException(status_code=422, detail=EVIDENCE_NOT_IN_CASE_DETAIL) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _approval_out(pool, approval)


@router.post("/feedback/{kind}/{feedback_id}/close", response_model=FeedbackResolutionOut)
async def close_feedback_endpoint(
    kind: FeedbackKind,
    feedback_id: int,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
    payload: CloseFeedbackRequest | None = None,
) -> FeedbackResolutionOut:
    pool = request.app.state.db_pool
    feedback = await _load_feedback_ref(pool, kind, feedback_id)
    if feedback is None:
        raise HTTPException(status_code=404, detail=FEEDBACK_NOT_FOUND_DETAIL)
    request_payload = payload or CloseFeedbackRequest()
    if request_payload.linked_case_id is not None:
        await _case_or_404(pool, request_payload.linked_case_id)
    record, _created = await close_feedback(
        pool,
        feedback_kind=kind,
        feedback_id=feedback_id,
        resolved_by_account_id=actor.id,
        resolution_note=request_payload.resolution_note,
        linked_case_id=request_payload.linked_case_id,
        resolved_at=request.app.state.clock.now(),
    )
    return _resolution_out(record)


@router.post("/cases/{case_id}/close", response_model=CaseOut)
async def close_case_endpoint(
    case_id: int,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> CaseOut:
    pool = request.app.state.db_pool
    await _case_or_404(pool, case_id)
    record = await close_case(
        pool,
        case_id=case_id,
        closed_by_account_id=actor.id,
        closed_at=request.app.state.clock.now(),
    )
    if record is None:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND_DETAIL)
    return _case_out(record)


@router.post("/schedule/sync", response_model=ScheduleSyncOut)
async def sync_schedule_endpoint(
    request: Request,
    _account: Annotated[Account, Depends(require_admin_write)],
) -> ScheduleSyncOut:
    state = request.app.state
    return await sync_schedule(
        state.db_pool,
        corpus_dir=state.settings.resolved_corpus_dir(),
        now=state.clock.now(),
    )


@router.get("/export.csv")
async def export_csv_endpoint(
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
) -> Response:
    state = request.app.state
    csv_text = await export_register_csv(state.db_pool)
    filename = f"copilot-register-{local_date(state.clock.now()).isoformat()}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
