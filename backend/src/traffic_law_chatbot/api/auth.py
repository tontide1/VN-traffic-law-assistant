"""Endpoint `/api/auth/*`: đăng ký, đăng nhập, phiên, hồ sơ và mật khẩu (P4-01)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field

from traffic_law_chatbot.api.deps import (
    ACCOUNT_LOCKED_DETAIL,
    SESSION_EXPIRED_DETAIL,
    enforce_origin,
    get_client_ip,
    require_account,
)
from traffic_law_chatbot.db.accounts import Account, EmailExists, normalize_email
from traffic_law_chatbot.db.sessions import SessionRepository
from traffic_law_chatbot.security.rate_limit import (
    LOGIN_IP_LIMIT,
    LOGIN_IP_WINDOW,
    LOGIN_PAIR_LIMIT,
    LOGIN_PAIR_WINDOW,
    PASSWORD_CHANGE_LIMIT,
    PASSWORD_CHANGE_WINDOW,
    REGISTER_IP_LIMIT,
    REGISTER_IP_WINDOW,
    RateLimiter,
    Reservation,
)
from traffic_law_chatbot.security.sessions import (
    SESSION_COOKIE_NAME,
    USER_SCOPE,
    clear_session_cookie,
    generate_session_token,
    hash_session_token,
    session_expiry,
    set_session_cookie,
)

router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(enforce_origin)])

LOGIN_FAILED_DETAIL = "Sai email hoặc mật khẩu"
WRONG_PASSWORD_DETAIL = "Mật khẩu hiện tại không đúng"
DUPLICATE_EMAIL_DETAIL = "Email đã được đăng ký"
RATE_LIMITED_DETAIL = "Quá nhiều yêu cầu, thử lại sau."
RATE_LIMITED_CODE = "qua_nhieu_yeu_cau"
DISPLAY_NAME_MAX_CHARS = 40


class CredentialsRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class DisplayNameRequest(BaseModel):
    display_name: str | None = Field(max_length=DISPLAY_NAME_MAX_CHARS)


class PasswordChangeRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)


class AccountOut(BaseModel):
    email: str
    is_admin: bool
    role: Literal["user", "admin", "super_admin"]
    display_name: str | None
    created_at: datetime


def _account_out(account: Account) -> AccountOut:
    return AccountOut(
        email=account.email,
        is_admin=account.is_admin,
        role=account.role,
        display_name=account.display_name,
        created_at=account.created_at,
    )


def _rate_limited() -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": RATE_LIMITED_DETAIL, "code": RATE_LIMITED_CODE},
    )


def _release_reservations(limiter: RateLimiter, reservations: tuple[Reservation | None, ...]) -> None:
    for reservation in reservations:
        if reservation is not None:
            limiter.release(reservation)


async def _new_session(
    account_id: int,
    request: Request,
    response: Response,
    sessions: SessionRepository,
) -> None:
    state = request.app.state
    token = generate_session_token()
    await sessions.create(
        account_id=account_id,
        scope=USER_SCOPE,
        token_hash=hash_session_token(token),
        expires_at=session_expiry(state.clock),
    )
    set_session_cookie(response, token, state.settings)


@router.post("/register", response_model=AccountOut)
async def register(
    payload: CredentialsRequest,
    request: Request,
    response: Response,
    ip: Annotated[str, Depends(get_client_ip)],
) -> AccountOut | JSONResponse:
    state = request.app.state
    limiter: RateLimiter = state.rate_limiter
    register_key = f"register-ip:{ip}"
    # Ghi nhận lượt trước khi băm để nhiều request song song không cùng lọt cửa sổ.
    if limiter.reserve(register_key, REGISTER_IP_LIMIT, REGISTER_IP_WINDOW) is None:
        return _rate_limited()

    password_hash = await state.password_hasher.hash_async(payload.password)
    try:
        account = await state.account_repository.create(payload.email, password_hash)
    except EmailExists as exc:
        raise HTTPException(status_code=409, detail=DUPLICATE_EMAIL_DETAIL) from exc

    await _new_session(account.id, request, response, state.session_repository)
    return _account_out(account)


@router.post("/login", response_model=AccountOut)
async def login(
    payload: CredentialsRequest,
    request: Request,
    response: Response,
    ip: Annotated[str, Depends(get_client_ip)],
) -> AccountOut | JSONResponse:
    state = request.app.state
    limiter: RateLimiter = state.rate_limiter
    email = normalize_email(payload.email)
    pair_key = f"login-pair:{ip}:{email}"
    ip_key = f"login-ip:{ip}"
    # Chiếm chỗ trước khi verify: mọi request song song đều thấy bộ đếm đã tăng.
    pair_reservation = limiter.reserve(pair_key, LOGIN_PAIR_LIMIT, LOGIN_PAIR_WINDOW)
    ip_reservation = limiter.reserve(ip_key, LOGIN_IP_LIMIT, LOGIN_IP_WINDOW)
    if pair_reservation is None or ip_reservation is None:
        _release_reservations(limiter, (pair_reservation, ip_reservation))
        return _rate_limited()

    account = await state.account_repository.find_by_email(email)
    if account is None:
        # Vẫn băm để thời gian phản hồi không tiết lộ email có tồn tại hay không.
        await state.password_hasher.verify_dummy_async(payload.password)
        raise HTTPException(status_code=401, detail=LOGIN_FAILED_DETAIL)
    if account.locked:
        raise HTTPException(status_code=403, detail=ACCOUNT_LOCKED_DETAIL)

    valid = await state.password_hasher.verify_async(account.password_hash, payload.password)
    if not valid:
        raise HTTPException(status_code=401, detail=LOGIN_FAILED_DETAIL)

    # Đăng nhập đúng không tiêu hạn mức: trả chỗ đã chiếm và xoá lịch sử sai của cặp (ip,email).
    _release_reservations(limiter, (pair_reservation, ip_reservation))
    limiter.reset(pair_key)
    if await state.password_hasher.needs_rehash_async(account.password_hash):
        new_hash = await state.password_hasher.hash_async(payload.password)
        await state.account_repository.update_password(account.id, new_hash)
    # Dọn phiên hết hạn của chính tài khoản trước khi thêm phiên mới.
    await state.session_repository.delete_expired(account.id, now=state.clock.now())
    await _new_session(account.id, request, response, state.session_repository)
    return _account_out(account)


@router.post("/logout", status_code=204)
async def logout(request: Request) -> Response:
    state = request.app.state
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        found = await state.session_repository.find_account(
            hash_session_token(token),
            USER_SCOPE,
            now=state.clock.now(),
        )
        if found is not None:
            await state.session_repository.revoke(found.session_id)
    response = Response(status_code=204)
    clear_session_cookie(response, state.settings)
    return response


@router.get("/me", response_model=AccountOut)
async def get_me(account: Annotated[Account, Depends(require_account)]) -> AccountOut:
    return _account_out(account)


@router.patch("/me", response_model=AccountOut)
async def update_me(
    payload: DisplayNameRequest,
    request: Request,
    account: Annotated[Account, Depends(require_account)],
) -> AccountOut:
    display_name = (payload.display_name or "").strip() or None
    updated = await request.app.state.account_repository.update_display_name(account.id, display_name)
    if updated is None:
        raise HTTPException(status_code=401, detail=SESSION_EXPIRED_DETAIL)
    return _account_out(updated)


@router.post("/password", status_code=204)
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    account: Annotated[Account, Depends(require_account)],
) -> Response:
    state = request.app.state
    limiter: RateLimiter = state.rate_limiter
    key = f"password-change:account:{account.id}"
    # Chiếm chỗ trước khi verify để thử mật khẩu cũ song song không lọt cửa sổ.
    reservation = limiter.reserve(key, PASSWORD_CHANGE_LIMIT, PASSWORD_CHANGE_WINDOW)
    if reservation is None:
        return _rate_limited()
    valid = await state.password_hasher.verify_async(account.password_hash, payload.old_password)
    if not valid:
        raise HTTPException(status_code=401, detail=WRONG_PASSWORD_DETAIL)
    limiter.release(reservation)
    limiter.reset(key)
    password_hash = await state.password_hasher.hash_async(payload.new_password)
    await state.account_repository.change_password(
        account.id,
        password_hash,
        except_session_id=request.state.session_id,
        now=state.clock.now(),
    )
    return Response(status_code=204)
