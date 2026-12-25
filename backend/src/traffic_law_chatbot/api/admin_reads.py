"""Endpoint đọc vận hành `/api/admin/*`: traces, feedback và usage (P5-03, spec §2.3)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from traffic_law_chatbot.api.admin_deps import require_admin
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.admin_reads import (
    DEFAULT_LIMIT,
    TRACE_STATUSES,
    AdminReadsRepository,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

INVALID_STATUS_DETAIL = "status không hợp lệ"
TRACE_NOT_FOUND_DETAIL = "Không tìm thấy trace"


class AdminTraceOut(BaseModel):
    id: int
    created_at: datetime
    account_id: int | None
    status: str
    intent: str | None
    degraded: bool
    cost_usd: float
    latency_ms: int
    cau_hoi: str | None


class AdminTraceDetailOut(BaseModel):
    id: int
    created_at: datetime
    status: str
    cost_usd: float
    latency_ms: int
    detail: Any


class AdminFeedbackOut(BaseModel):
    id: int
    trace_id: int
    kind: Literal["rating", "citation"]
    rating: int | None
    note: str | None
    chunk_id: str | None
    reason: str | None
    address: str | None
    created_at: datetime
    status: str
    intent: str | None
    cau_hoi: str | None


class AdminUsageOut(BaseModel):
    account_id: int
    email: str
    turns: int
    cost_usd: float
    last_active_at: datetime | None
    last_status: str | None


def get_admin_reads_repository(request: Request) -> AdminReadsRepository:
    """Repository đọc dựng từ pool của app; ticket 06 có thể tiêm sẵn qua `app.state`."""
    repository = getattr(request.app.state, "admin_reads_repository", None)
    if repository is not None:
        return repository
    return AdminReadsRepository(request.app.state.db_pool)


@router.get("/traces", response_model=list[AdminTraceOut])
async def list_admin_traces(
    _account: Annotated[Account, Depends(require_admin)],
    repository: Annotated[AdminReadsRepository, Depends(get_admin_reads_repository)],
    limit: int = Query(default=DEFAULT_LIMIT),
    offset: int = Query(default=0),
    status: str | None = Query(default=None),
) -> list[AdminTraceOut]:
    if status is not None and status not in TRACE_STATUSES:
        raise HTTPException(status_code=400, detail=INVALID_STATUS_DETAIL)
    rows = await repository.list_traces(limit=limit, offset=offset, status=status)
    return [
        AdminTraceOut(
            id=row.id,
            created_at=row.created_at,
            account_id=row.account_id,
            status=row.status,
            intent=row.intent,
            degraded=row.degraded,
            cost_usd=row.cost_usd,
            latency_ms=row.latency_ms,
            cau_hoi=row.cau_hoi,
        )
        for row in rows
    ]


@router.get("/traces/{trace_id}", response_model=AdminTraceDetailOut)
async def get_admin_trace(
    trace_id: int,
    _account: Annotated[Account, Depends(require_admin)],
    repository: Annotated[AdminReadsRepository, Depends(get_admin_reads_repository)],
) -> AdminTraceDetailOut:
    row = await repository.get_trace(trace_id)
    if row is None:
        raise HTTPException(status_code=404, detail=TRACE_NOT_FOUND_DETAIL)
    return AdminTraceDetailOut(
        id=row.id,
        created_at=row.created_at,
        status=row.status,
        cost_usd=row.cost_usd,
        latency_ms=row.latency_ms,
        detail=row.detail,
    )


@router.get("/feedback", response_model=list[AdminFeedbackOut])
async def list_admin_feedback(
    _account: Annotated[Account, Depends(require_admin)],
    repository: Annotated[AdminReadsRepository, Depends(get_admin_reads_repository)],
    limit: int = Query(default=DEFAULT_LIMIT),
    offset: int = Query(default=0),
    open_only: bool = False,
    kind: Literal["rating", "citation"] | None = None,
    feedback_id: int | None = Query(default=None, gt=0),
) -> list[AdminFeedbackOut]:
    rows = await repository.list_feedback(
        limit=limit, offset=offset, open_only=open_only, kind=kind, feedback_id=feedback_id,
    )
    return [
        AdminFeedbackOut(
            id=row.id,
            trace_id=row.trace_id,
            kind=row.kind,
            rating=row.rating,
            note=row.note,
            chunk_id=row.chunk_id,
            reason=row.reason,
            address=row.address,
            created_at=row.created_at,
            status=row.status,
            intent=row.intent,
            cau_hoi=row.cau_hoi,
        )
        for row in rows
    ]


@router.get("/usage", response_model=list[AdminUsageOut])
async def list_admin_usage(
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
    repository: Annotated[AdminReadsRepository, Depends(get_admin_reads_repository)],
) -> list[AdminUsageOut]:
    state = request.app.state
    timezone_name = getattr(state.settings, "app_timezone", "Asia/Ho_Chi_Minh")
    rows = await repository.list_usage(now=state.clock.now(), tz=ZoneInfo(timezone_name))
    return [
        AdminUsageOut(
            account_id=row.account_id,
            email=row.email,
            turns=row.turns,
            cost_usd=row.cost_usd,
            last_active_at=row.last_active_at,
            last_status=row.last_status,
        )
        for row in rows
    ]
