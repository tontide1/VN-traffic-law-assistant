"""Router `/api/admin/law-check/*` cho chức năng kiểm tra văn bản luật lỗi thời (ADR-0018).

GET dùng `require_admin`; POST/PUT dùng `require_admin_write` (Origin + CSRF).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from traffic_law_chatbot.api.admin_deps import require_admin, require_admin_write
from traffic_law_chatbot.copilot.budget import CopilotBudgetError
from traffic_law_chatbot.copilot.law_checker import (
    LawCheckBusyError,
    LawCheckDocNotFoundError,
    LawCheckerService,
)
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.documents import DocumentRepository
from traffic_law_chatbot.db.law_checks import LawCheckResult, LawCheckSchedule

router = APIRouter(prefix="/api/admin/law-check", tags=["admin-law-check"])


class AmendingDocOut(BaseModel):
    doc_number: str = ""
    title: str = ""
    effective_on: str | None = None
    url: str | None = None
    note: str = ""


class LawSourceOut(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""
    domain: str = ""


class LawCheckResultOut(BaseModel):
    id: int
    doc_id: str
    provision_ref: str | None
    trigger_kind: Literal["manual", "scheduled"]
    status: Literal["running", "up_to_date", "outdated", "repealed", "unverified", "error"]
    summary: str
    amending_docs: list[AmendingDocOut]
    sources: list[LawSourceOut]
    cost_usd: float
    checked_at: datetime
    completed_at: datetime | None
    acknowledged_at: datetime | None


class LawCheckScheduleOut(BaseModel):
    enabled: bool
    interval_days: int
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_status: str
    last_summary: dict[str, Any]
    updated_at: datetime


class LawCheckDocumentOut(BaseModel):
    doc_id: str
    number: str
    title: str
    corpus_status: str
    effective: str | None
    loaded: bool
    latest_check: LawCheckResultOut | None


class LawCheckOverviewOut(BaseModel):
    documents: list[LawCheckDocumentOut]
    schedule: LawCheckScheduleOut
    active_job: dict[str, Any] | None


class LawProvisionItemOut(BaseModel):
    id: str | None
    address: str | None
    kind: str


class RunLawCheckRequest(BaseModel):
    mode: Literal["single", "all"] = "single"
    doc_id: str | None = None
    provision_ref: str | None = Field(default=None, max_length=160)


class RunLawCheckOut(BaseModel):
    mode: Literal["single", "all"]
    result: LawCheckResultOut | None = None
    active_job: dict[str, Any] | None = None


class UpdateScheduleRequest(BaseModel):
    enabled: bool | None = None
    interval_days: int | None = Field(default=None, ge=1, le=365)


def _result_out(item: LawCheckResult) -> LawCheckResultOut:
    return LawCheckResultOut(
        id=item.id,
        doc_id=item.doc_id,
        provision_ref=item.provision_ref,
        trigger_kind=item.trigger_kind,
        status=item.status,
        summary=item.summary,
        amending_docs=[AmendingDocOut(**d) for d in item.amending_docs if isinstance(d, dict)],
        sources=[LawSourceOut(**s) for s in item.sources if isinstance(s, dict) and s.get("url")],
        cost_usd=item.cost_usd,
        checked_at=item.checked_at,
        completed_at=item.completed_at,
        acknowledged_at=item.acknowledged_at,
    )


def _schedule_out(item: LawCheckSchedule) -> LawCheckScheduleOut:
    return LawCheckScheduleOut(
        enabled=item.enabled,
        interval_days=item.interval_days,
        last_run_at=item.last_run_at,
        next_run_at=item.next_run_at,
        last_status=item.last_status,
        last_summary=item.last_summary,
        updated_at=item.updated_at,
    )


def get_law_checker(request: Request) -> LawCheckerService:
    service = getattr(request.app.state, "law_checker", None)
    if service is None:
        state = request.app.state
        service = LawCheckerService(
            pool=state.db_pool,
            settings=state.settings,
            pipeline=state.pipeline,
            clock=state.clock,
            http_client=getattr(state, "http_client", None),
        )
        state.law_checker = service
    return service


@router.get("/documents", response_model=LawCheckOverviewOut)
async def list_law_check_documents(
    _actor: Annotated[Account, Depends(require_admin)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
) -> LawCheckOverviewOut:
    now = checker.clock.now()
    docs = await checker.repository.list_documents_with_latest()
    schedule = await checker.repository.get_schedule(now=now)
    return LawCheckOverviewOut(
        documents=[
            LawCheckDocumentOut(
                doc_id=d.doc_id,
                number=d.number,
                title=d.title,
                corpus_status=d.corpus_status,
                effective=d.effective,
                loaded=d.loaded,
                latest_check=_result_out(d.latest_check) if d.latest_check else None,
            )
            for d in docs
        ],
        schedule=_schedule_out(schedule),
        active_job=checker.active_job(),
    )


@router.get("/documents/{doc_id:path}/provisions", response_model=list[LawProvisionItemOut])
async def list_document_provisions(
    doc_id: str,
    request: Request,
    _actor: Annotated[Account, Depends(require_admin)],
) -> list[LawProvisionItemOut]:
    repo = DocumentRepository(request.app.state.db_pool)
    rows = await repo.list_provisions(doc_id)
    return [
        LawProvisionItemOut(id=row.id, address=row.address, kind=row.kind)
        for row in rows
        if row.address
    ][:300]


@router.get("/results", response_model=list[LawCheckResultOut])
async def list_law_check_results(
    _actor: Annotated[Account, Depends(require_admin)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
    doc_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[LawCheckResultOut]:
    rows = await checker.repository.list_results(doc_id=doc_id, status=status, limit=limit)
    return [_result_out(row) for row in rows]


@router.post("/run", response_model=RunLawCheckOut)
async def run_law_check(
    payload: RunLawCheckRequest,
    actor: Annotated[Account, Depends(require_admin_write)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
) -> RunLawCheckOut:
    if payload.mode == "all":
        try:
            job = await checker.start_check_all(trigger_kind="manual", actor_account_id=actor.id)
        except LawCheckBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return RunLawCheckOut(mode="all", active_job=job)

    if not payload.doc_id or not payload.doc_id.strip():
        raise HTTPException(status_code=400, detail="Cần chọn doc_id để kiểm tra.")
    try:
        result = await checker.check_document(
            doc_id=payload.doc_id.strip(),
            provision_ref=payload.provision_ref,
            trigger_kind="manual",
            actor_account_id=actor.id,
        )
    except LawCheckDocNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CopilotBudgetError as exc:
        raise HTTPException(status_code=402, detail=f"Ngân sách Copilot đã chạm trần ({exc.reason}).") from exc
    return RunLawCheckOut(mode="single", result=_result_out(result), active_job=checker.active_job())


@router.post("/stop")
async def stop_law_check(
    _actor: Annotated[Account, Depends(require_admin_write)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
) -> dict[str, Any]:
    stopped = checker.request_stop()
    return {"stop_requested": stopped, "active_job": checker.active_job()}


@router.put("/schedule", response_model=LawCheckScheduleOut)
async def update_law_check_schedule(
    payload: UpdateScheduleRequest,
    _actor: Annotated[Account, Depends(require_admin_write)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
) -> LawCheckScheduleOut:
    schedule = await checker.repository.update_schedule(
        now=checker.clock.now(),
        enabled=payload.enabled,
        interval_days=payload.interval_days,
    )
    return _schedule_out(schedule)


@router.post("/results/{result_id}/ack", response_model=LawCheckResultOut)
async def acknowledge_law_check_result(
    result_id: int,
    actor: Annotated[Account, Depends(require_admin_write)],
    checker: Annotated[LawCheckerService, Depends(get_law_checker)],
) -> LawCheckResultOut:
    updated = await checker.repository.acknowledge_result(
        result_id=result_id,
        account_id=actor.id,
        now=checker.clock.now(),
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy kết quả kiểm tra.")
    return _result_out(updated)
