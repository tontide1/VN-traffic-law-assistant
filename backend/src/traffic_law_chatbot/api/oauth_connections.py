"""Quản lý Kết nối OAuth MCP của người dùng ngoài `/api/*` (T11, ADR-0011)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from traffic_law_chatbot.api.deps import require_oauth_account
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.oauth_grants import (
    OAuthConnectionForbidden,
    OAuthConnectionNotFound,
)

OAUTH_CONNECTIONS_PATH = "/oauth/account/connections"
OAUTH_CONNECTION_BY_ID_PATH = "/oauth/account/connections/{grant_id}"
CONNECTION_NOT_FOUND_DETAIL = "Không tìm thấy kết nối OAuth"
CONNECTION_FORBIDDEN_DETAIL = "Không có quyền thu hồi kết nối này"

router = APIRouter(tags=["oauth"])


class OAuthConnectionOut(BaseModel):
    grant_id: str
    client_name: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None


class OAuthConnectionsOut(BaseModel):
    connections: list[OAuthConnectionOut]


def _parse_grant_id(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit():
        raise HTTPException(status_code=404, detail=CONNECTION_NOT_FOUND_DETAIL)
    value = int(raw)
    if value <= 0 or value > 2**63 - 1:
        raise HTTPException(status_code=404, detail=CONNECTION_NOT_FOUND_DETAIL)
    return value


@router.get(OAUTH_CONNECTIONS_PATH, response_model=OAuthConnectionsOut, include_in_schema=False)
async def list_connections(
    request: Request,
    account: Annotated[Account, Depends(require_oauth_account)],
) -> OAuthConnectionsOut:
    connections = await request.app.state.oauth_grant_repository.list_active_connections(
        account.id,
        now=request.app.state.clock.now(),
    )
    return OAuthConnectionsOut(
        connections=[
            OAuthConnectionOut(
                grant_id=str(connection.grant_id),
                client_name=connection.client_name,
                created_at=connection.created_at,
                expires_at=connection.expires_at,
                last_used_at=connection.last_used_at,
            )
            for connection in connections
        ]
    )


@router.delete(OAUTH_CONNECTION_BY_ID_PATH, status_code=204, include_in_schema=False)
async def revoke_connection(
    grant_id: str,
    request: Request,
    account: Annotated[Account, Depends(require_oauth_account)],
) -> Response:
    try:
        await request.app.state.oauth_grant_repository.revoke_connection(
            account_id=account.id,
            grant_id=_parse_grant_id(grant_id),
            now=request.app.state.clock.now(),
        )
    except OAuthConnectionNotFound as exc:
        raise HTTPException(status_code=404, detail=CONNECTION_NOT_FOUND_DETAIL) from exc
    except OAuthConnectionForbidden as exc:
        raise HTTPException(status_code=403, detail=CONNECTION_FORBIDDEN_DETAIL) from exc
    return Response(status_code=204)
