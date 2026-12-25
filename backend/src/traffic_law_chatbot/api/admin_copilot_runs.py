"""Route Run/SSE/Budget của Admin Copilot (Ticket 05), tách khỏi router Manual API (Ticket 02)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from traffic_law_chatbot.api.admin_deps import require_admin, require_admin_write
from traffic_law_chatbot.copilot.runtime import (
    ActiveRunConflictError,
    BudgetExhaustedError,
    CaseNotFoundError,
    CopilotRunManager,
    EngineNotAllowedError,
    EngineUnavailableError,
    RunNotFoundError,
    RunNotResumableError,
)
from traffic_law_chatbot.db.accounts import Account

router = APIRouter(prefix="/api/admin/copilot", tags=["admin"])

RUN_NOT_FOUND_DETAIL = "Không tìm thấy run"
CASE_NOT_FOUND_DETAIL = "Không tìm thấy hồ sơ"
INVALID_LAST_EVENT_ID_DETAIL = "Last-Event-ID không hợp lệ"
MANAGER_UNAVAILABLE_DETAIL = "Copilot runtime chưa sẵn sàng"

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class RunStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine_mode: Literal["workflow", "agent"] | None = None


class ResumeRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunOut(BaseModel):
    id: int
    case_id: int
    engine_mode: Literal["workflow", "agent"]
    status: Literal["running", "draft_ready", "unverified", "stopped", "paused_restart", "paused_budget", "error"]
    step_count: int
    tool_call_count: int
    cost_usd: float
    cost_unknown: bool
    last_call_uncertain: bool
    cancel_requested_at: datetime | None
    state: dict[str, Any]
    draft: Any | None


class EnginePolicyOut(BaseModel):
    status: Literal["pending", "accepted", "manual_only"]
    allowed_engines: list[Literal["workflow", "agent"]]
    default_engine: Literal["workflow", "agent"] | None


class BudgetOut(BaseModel):
    month: str
    limit: float
    warning: float
    spent: float
    reserved: float
    remaining: float
    warning_active: bool
    engine_policy: EnginePolicyOut


def get_copilot_run_manager(request: Request) -> CopilotRunManager:
    manager = getattr(request.app.state, "copilot_run_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail=MANAGER_UNAVAILABLE_DETAIL)
    return manager


def raise_runtime_http(error: Exception) -> None:
    if isinstance(error, RunNotFoundError):
        raise HTTPException(status_code=404, detail=RUN_NOT_FOUND_DETAIL) from error
    if isinstance(error, CaseNotFoundError):
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND_DETAIL) from error
    if isinstance(error, EngineNotAllowedError):
        raise HTTPException(status_code=403, detail=str(error)) from error
    if isinstance(error, ActiveRunConflictError):
        raise HTTPException(status_code=409, detail=str(error)) from error
    if isinstance(error, RunNotResumableError):
        raise HTTPException(status_code=409, detail=str(error)) from error
    if isinstance(error, BudgetExhaustedError):
        raise HTTPException(status_code=402, detail=str(error)) from error
    if isinstance(error, EngineUnavailableError):
        raise HTTPException(status_code=503, detail=str(error)) from error
    raise error


def _run_out(run: Any) -> RunOut:
    return RunOut(**run.as_dict())


@router.get("/budget", response_model=BudgetOut)
async def get_copilot_budget(
    _account: Annotated[Account, Depends(require_admin)],
    manager: Annotated[CopilotRunManager, Depends(get_copilot_run_manager)],
) -> BudgetOut:
    snapshot = await manager.get_budget()
    return BudgetOut(**snapshot.as_dict())


@router.post("/cases/{case_id}/runs", response_model=RunOut, status_code=201)
async def start_copilot_run(
    case_id: int,
    _account: Annotated[Account, Depends(require_admin_write)],
    manager: Annotated[CopilotRunManager, Depends(get_copilot_run_manager)],
    body: Annotated[RunStartIn | None, Body()] = None,
) -> RunOut:
    try:
        run = await manager.start_run(
            case_id=case_id,
            engine_mode=body.engine_mode if body is not None else None,
        )
    except (RunNotFoundError, CaseNotFoundError, EngineNotAllowedError, ActiveRunConflictError,
            BudgetExhaustedError, EngineUnavailableError) as error:
        raise_runtime_http(error)
    return _run_out(run)


@router.get("/runs/{run_id}/stream")
async def stream_copilot_run(
    run_id: int,
    request: Request,
    _account: Annotated[Account, Depends(require_admin)],
    manager: Annotated[CopilotRunManager, Depends(get_copilot_run_manager)],
) -> StreamingResponse:
    raw_last_event_id = request.headers.get("last-event-id")
    after_seq = 0
    if raw_last_event_id is not None and raw_last_event_id.strip():
        try:
            after_seq = int(raw_last_event_id.strip())
            if after_seq < 0:
                raise ValueError
        except ValueError as error:
            raise HTTPException(status_code=400, detail=INVALID_LAST_EVENT_ID_DETAIL) from error
    run = await manager.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=RUN_NOT_FOUND_DETAIL)

    async def frames():
        try:
            async for frame in manager.stream_frames(run_id, after_seq=after_seq):
                yield frame
        except RunNotFoundError:
            return

    return StreamingResponse(frames(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/runs/{run_id}/stop", response_model=RunOut)
async def stop_copilot_run(
    run_id: int,
    _account: Annotated[Account, Depends(require_admin_write)],
    manager: Annotated[CopilotRunManager, Depends(get_copilot_run_manager)],
) -> RunOut:
    try:
        run = await manager.stop_run(run_id)
    except (RunNotFoundError, CaseNotFoundError, EngineNotAllowedError, ActiveRunConflictError,
            RunNotResumableError, BudgetExhaustedError, EngineUnavailableError) as error:
        raise_runtime_http(error)
    return _run_out(run)


@router.post("/runs/{run_id}/resume", response_model=RunOut)
async def resume_copilot_run(
    run_id: int,
    _account: Annotated[Account, Depends(require_admin_write)],
    manager: Annotated[CopilotRunManager, Depends(get_copilot_run_manager)],
    body: Annotated[ResumeRunIn | None, Body()] = None,
) -> RunOut:
    try:
        run = await manager.resume_run(run_id)
    except (RunNotFoundError, CaseNotFoundError, EngineNotAllowedError, ActiveRunConflictError,
            RunNotResumableError, BudgetExhaustedError, EngineUnavailableError) as error:
        raise_runtime_http(error)
    return _run_out(run)
