"""Router Companion `/api/admin/copilot/companion/message` (Ticket 10 — ghép với Ticket 02).

Tách khỏi `admin_copilot.py` để Ticket 02/05/11 gộp router mà không sửa logic Companion.
Lệnh ghi/tốn phí/gửi dữ liệu ra ngoài bắt buộc `require_admin_write` (Origin + CSRF).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from traffic_law_chatbot.api.admin_deps import require_admin_write
from traffic_law_chatbot.copilot.companion import (
    CompanionMessageRequest,
    CompanionOrchestrator,
    CompanionResponse,
    CompanionRunBlocked,
    CompanionRunConflict,
)
from traffic_law_chatbot.db.accounts import Account

router = APIRouter(prefix="/api/admin/copilot", tags=["admin"])

COMPANION_UNAVAILABLE_DETAIL = "AI Agent đồng hành chưa được cấu hình"

_RUNTIME_EXCEPTION_STATUS: dict[str, int] = {
    "EngineNotAllowedError": 403,
    "ActiveRunConflictError": 409,
    "BudgetExhaustedError": 402,
    "CaseNotFoundError": 404,
    "RunNotFoundError": 404,
    "RunNotResumableError": 409,
    "EngineUnavailableError": 503,
}


def _build_orchestrator_from_state(state: object) -> CompanionOrchestrator | None:
    """Ghép Companion từ các thành phần dùng chung đã wire trên `app.state` (integration)."""
    run_manager = getattr(state, "copilot_run_manager", None)
    llm = getattr(state, "llm_client", None)
    pipeline = getattr(state, "pipeline", None)
    settings = getattr(state, "settings", None)
    pool = getattr(state, "db_pool", None)
    clock = getattr(state, "clock", None)
    if run_manager is None or llm is None or settings is None or pool is None or clock is None:
        return None
    if getattr(pipeline, "copilot", None) is None:
        return None
    # Import cục bộ để router vẫn nạp được trước khi phân hệ Copilot được ghép đủ; thiếu module
    # thì fail-fast, không có nhánh fallback coi như chưa cấu hình.
    from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
    from traffic_law_chatbot.copilot.privacy import PostgresPrivacyStore, PrivacyGuard

    budget = CopilotBudgetGuard(
        pool,
        pipeline_config=pipeline,
        settings=settings,
        clock=clock,
    )
    return CompanionOrchestrator(
        privacy=PrivacyGuard(PostgresPrivacyStore(pool)),
        budget=budget,
        run_manager=run_manager,
        llm=llm,
        model=budget.configured_model,
        provider=budget.default_provider_routing(),
    )


def get_companion_orchestrator(request: Request) -> CompanionOrchestrator:
    state = request.app.state
    orchestrator = getattr(state, "copilot_companion", None)
    if orchestrator is None:
        orchestrator = _build_orchestrator_from_state(state)
    if orchestrator is None:
        raise HTTPException(status_code=503, detail=COMPANION_UNAVAILABLE_DETAIL)
    return orchestrator


@router.post("/companion/message", response_model=CompanionResponse)
async def send_companion_message(
    payload: CompanionMessageRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> CompanionResponse:
    orchestrator = get_companion_orchestrator(request)
    try:
        return await orchestrator.handle_message(
            message=payload.message,
            context=payload.context,
            actor_account_id=actor.id,
        )
    except HTTPException:
        raise
    except CompanionRunBlocked as exc:
        raise HTTPException(status_code=403, detail=exc.detail) from exc
    except CompanionRunConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    except Exception as exc:
        status_code = getattr(exc, "status_code", None) or _RUNTIME_EXCEPTION_STATUS.get(
            type(exc).__name__
        )
        if status_code is not None:
            detail = getattr(exc, "detail", None) or str(exc) or "Không thể khởi động điều tra"
            raise HTTPException(status_code=status_code, detail=detail) from exc
        raise
