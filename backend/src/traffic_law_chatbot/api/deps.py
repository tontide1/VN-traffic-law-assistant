"""Dependency dùng chung: phiên hiện tại, origin, client IP cho auth/chat/feedback (P4)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.security import origin as origin_security
from traffic_law_chatbot.security.client_ip import client_ip_hash as compute_client_ip_hash
from traffic_law_chatbot.security.client_ip import resolve_client_ip
from traffic_law_chatbot.security.sessions import (
    SESSION_COOKIE_NAME,
    USER_SCOPE,
    cleared_session_cookie_header,
    hash_session_token,
)

SESSION_EXPIRED_DETAIL = "Phiên đã hết hạn"
ACCOUNT_LOCKED_DETAIL = "Tài khoản đã bị khoá"
OAUTH_ACCOUNT_AUTHORIZATION_DETAIL = "API tài khoản MCP chỉ dùng phiên cookie, không chấp nhận Authorization"


async def get_optional_account(request: Request) -> Account | None:
    """Cookie sai/hết hạn trả `None` để `/api/chat` coi như khách; tài khoản khoá trả 403."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    state = request.app.state
    found = await state.session_repository.find_account(
        hash_session_token(token),
        USER_SCOPE,
        now=state.clock.now(),
    )
    if found is None:
        return None
    if found.account.locked:
        raise HTTPException(status_code=403, detail=ACCOUNT_LOCKED_DETAIL)
    request.state.account = found.account
    request.state.session_id = found.session_id
    return found.account


async def require_account(
    request: Request,
    account: Annotated[Account | None, Depends(get_optional_account)],
) -> Account:
    if account is None:
        raise HTTPException(
            status_code=401,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"set-cookie": cleared_session_cookie_header(request.app.state.settings)},
        )
    return account


async def require_oauth_account(request: Request) -> Account:
    """Phiên cookie user cho API tài khoản MCP; từ chối Bearer và kiểm Origin theo phương thức."""
    if request.method.upper() in origin_security.SAFE_METHODS:
        enforce_origin_if_present(request)
    else:
        enforce_origin(request)
    if request.headers.get("authorization") is not None:
        raise HTTPException(status_code=403, detail=OAUTH_ACCOUNT_AUTHORIZATION_DETAIL)
    return await require_account(request, await get_optional_account(request))


def enforce_origin(request: Request) -> None:
    origin_security.enforce_origin(request, request.app.state.settings)


def enforce_origin_if_present(request: Request) -> None:
    origin_security.enforce_origin_if_present(request, request.app.state.settings)


def get_client_ip(request: Request) -> str:
    return resolve_client_ip(request, request.app.state.settings)


def get_client_ip_hash(request: Request) -> str:
    settings = request.app.state.settings
    return compute_client_ip_hash(resolve_client_ip(request, settings), settings)
