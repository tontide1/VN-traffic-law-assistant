"""API cookie user cài đặt MCP ngoài `/api/*`: công tắc Jev rerank theo tài khoản (ADR-0011)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from traffic_law_chatbot.api.deps import SESSION_EXPIRED_DETAIL, require_oauth_account
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.mcp.rerank import rerank_available

router = APIRouter(prefix="/oauth/account", tags=["oauth"])


class McpPreferencesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mcp_rerank_enabled: StrictBool


def _preferences(request: Request, enabled: bool) -> JSONResponse:
    state = request.app.state
    return JSONResponse(content={
        "mcp_rerank_enabled": enabled,
        "rerank_available": rerank_available(state.pipeline, state.settings, state.decision_client),
    })


@router.get("/preferences", include_in_schema=False)
async def get_mcp_preferences(
    request: Request,
    account: Annotated[Account, Depends(require_oauth_account)],
) -> JSONResponse:
    return _preferences(request, account.mcp_rerank_enabled)


@router.patch("/preferences", include_in_schema=False)
async def update_mcp_preferences(
    payload: McpPreferencesPayload,
    request: Request,
    account: Annotated[Account, Depends(require_oauth_account)],
) -> JSONResponse:
    updated = await request.app.state.account_repository.update_mcp_rerank_enabled(
        account.id,
        payload.mcp_rerank_enabled,
    )
    if updated is None:
        raise HTTPException(status_code=401, detail=SESSION_EXPIRED_DETAIL)
    return _preferences(request, updated)
