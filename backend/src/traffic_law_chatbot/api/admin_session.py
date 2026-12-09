"""Endpoint phiên quản trị `/api/admin/session` (P5-01, spec §2.1)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from traffic_law_chatbot.api.admin_deps import (
    ADMIN_REQUIRED_DETAIL,
    X_REQUESTED_WITH_DETAIL,
    require_admin,
)
from traffic_law_chatbot.api.auth import (
    LOGIN_FAILED_DETAIL,
    RATE_LIMITED_CODE,
    RATE_LIMITED_DETAIL,
    CredentialsRequest,
)
from traffic_law_chatbot.api.deps import ACCOUNT_LOCKED_DETAIL, enforce_origin, get_client_ip
from traffic_law_chatbot.db.accounts import Account, normalize_email
from traffic_law_chatbot.security.rate_limit import (
    LOGIN_IP_LIMIT,
    LOGIN_IP_WINDOW,
    LOGIN_PAIR_LIMIT,
    LOGIN_PAIR_WINDOW,
    RateLimiter,
    Reservation,
)
from traffic_law_chatbot.security.sessions import (
    ADMIN_COOKIE_NAME,
    ADMIN_SCOPE,
    admin_session_expiry,
    clear_admin_cookie,
    generate_session_token,
    hash_session_token,
    set_admin_cookie,
)

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(enforce_origin)])


class AdminSessionOut(BaseModel):
    email: str
    is_admin: bool
    role: Literal["user", "admin", "super_admin"]


def _admin_out(account: Account) -> AdminSessionOut:
    return AdminSessionOut(email=account.email, is_admin=account.is_admin, role=account.role)


def _rate_limited() -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": RATE_LIMITED_DETAIL, "code": RATE_LIMITED_CODE},
    )


def _release_reservations(limiter: RateLimiter, reservations: tuple[Reservation | None, ...]) -> None:
    for reservation in reservations:
        if reservation is not None:
            limiter.release(reservation)


@router.post("/session", response_model=AdminSessionOut)
async def create_admin_session(
    payload: CredentialsRequest,
    request: Request,
    response: Response,
    ip: Annotated[str, Depends(get_client_ip)],
) -> AdminSessionOut | JSONResponse:
    state = request.app.state
    limiter: RateLimiter = state.rate_limiter
    email = normalize_email(payload.email)
    pair_key = f"login-pair:{ip}:{email}"
    ip_key = f"login-ip:{ip}"
    pair_reservation = limiter.reserve(pair_key, LOGIN_PAIR_LIMIT, LOGIN_PAIR_WINDOW)
    ip_reservation = limiter.reserve(ip_key, LOGIN_IP_LIMIT, LOGIN_IP_WINDOW)
    if pair_reservation is None or ip_reservation is None:
        _release_reservations(limiter, (pair_reservation, ip_reservation))
        return _rate_limited()

    account = await state.account_repository.find_by_email(email)
    if account is None:
        await state.password_hasher.verify_dummy_async(payload.password)
        raise HTTPException(status_code=401, detail=LOGIN_FAILED_DETAIL)
    if account.locked:
        raise HTTPException(status_code=403, detail=ACCOUNT_LOCKED_DETAIL)

    valid = await state.password_hasher.verify_async(account.password_hash, payload.password)
    if not valid:
        raise HTTPException(status_code=401, detail=LOGIN_FAILED_DETAIL)
    if not account.is_admin:
        raise HTTPException(status_code=403, detail=ADMIN_REQUIRED_DETAIL)

    _release_reservations(limiter, (pair_reservation, ip_reservation))
    limiter.reset(pair_key)
    if await state.password_hasher.needs_rehash_async(account.password_hash):
        new_hash = await state.password_hasher.hash_async(payload.password)
        await state.account_repository.update_password(account.id, new_hash)
    await state.session_repository.delete_expired(account.id, now=state.clock.now())

    token = generate_session_token()
    await state.session_repository.create(
        account_id=account.id,
        scope=ADMIN_SCOPE,
        token_hash=hash_session_token(token),
        expires_at=admin_session_expiry(state.clock),
    )
    set_admin_cookie(response, token, state.settings)
    return _admin_out(account)


@router.get("/session", response_model=AdminSessionOut)
async def get_admin_session(
    account: Annotated[Account, Depends(require_admin)],
) -> AdminSessionOut:
    return _admin_out(account)


@router.delete("/session", status_code=204)
async def delete_admin_session(request: Request) -> Response:
    # Lệnh ghi nên bắt buộc X-Requested-With, nhưng không bắt buộc phiên: đủ header thì luôn 204.
    if request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(status_code=403, detail=X_REQUESTED_WITH_DETAIL)
    state = request.app.state
    token = request.cookies.get(ADMIN_COOKIE_NAME)
    if token:
        found = await state.session_repository.find_account(
            hash_session_token(token),
            ADMIN_SCOPE,
            now=state.clock.now(),
        )
        if found is not None:
            await state.session_repository.revoke(found.session_id)
    response = Response(status_code=204)
    clear_admin_cookie(response, state.settings)
    return response
