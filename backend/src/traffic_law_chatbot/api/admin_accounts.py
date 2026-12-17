"""Endpoint quản lý tài khoản `/api/admin/accounts/*` (P5-02, spec §2.2)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator

from traffic_law_chatbot.api.admin_deps import require_admin, require_admin_write
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.admin_accounts import (
    AdminAccount,
    AdminAccountNotFound,
    AdminAccountProtected,
    AdminAccountRepository,
    AdminRoleForbidden,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

ACCOUNT_NOT_FOUND_DETAIL = "Không tìm thấy tài khoản"
TEMP_PASSWORD_MIN_CHARS = 8
TEMP_PASSWORD_MAX_CHARS = 128


class AdminAccountOut(BaseModel):
    id: int
    email: str
    is_admin: bool
    role: Literal["user", "admin", "super_admin"]
    locked: bool
    created_at: datetime


class LockRequest(BaseModel):
    locked: bool


class PasswordRequest(BaseModel):
    password: str = Field(min_length=TEMP_PASSWORD_MIN_CHARS, max_length=TEMP_PASSWORD_MAX_CHARS)


class RoleRequest(BaseModel):
    is_admin: bool | None = None
    role: Literal["user", "admin", "super_admin"] | None = None

    @model_validator(mode="after")
    def _require_role_or_is_admin(self) -> RoleRequest:
        if self.role is None and self.is_admin is None:
            raise ValueError("phải cung cấp role hoặc is_admin")
        return self

    def resolved_role(self) -> str:
        # `role` thắng khi body có cả hai dạng; `is_admin` chỉ uyển chuyển cũ của frontend.
        if self.role is not None:
            return self.role
        return "admin" if self.is_admin else "user"


def _repository(request: Request) -> AdminAccountRepository:
    return AdminAccountRepository(request.app.state.db_pool)


def _account_out(account: AdminAccount) -> AdminAccountOut:
    return AdminAccountOut(
        id=account.id,
        email=account.email,
        is_admin=account.is_admin,
        role=account.role,
        locked=account.locked,
        created_at=account.created_at,
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail=ACCOUNT_NOT_FOUND_DETAIL)


@router.get("/accounts", response_model=list[AdminAccountOut])
async def list_accounts(
    request: Request,
    actor: Annotated[Account, Depends(require_admin)],
) -> list[AdminAccountOut]:
    return [_account_out(account) for account in await _repository(request).list_accounts()]


@router.post("/accounts/{account_id}/lock")
async def set_locked(
    account_id: int,
    payload: LockRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> dict[str, bool]:
    try:
        await _repository(request).set_locked(
            actor_id=actor.id,
            actor_role=actor.role,
            target_id=account_id,
            locked=payload.locked,
            now=request.app.state.clock.now(),
        )
    except AdminAccountNotFound as exc:
        raise _not_found() from exc
    except AdminRoleForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AdminAccountProtected as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    return {"ok": True}


@router.post("/accounts/{account_id}/password")
async def set_password(
    account_id: int,
    payload: PasswordRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> dict[str, bool]:
    repository = _repository(request)
    if await repository.get(account_id) is None:
        raise _not_found()
    password_hash = await request.app.state.password_hasher.hash_async(payload.password)
    # Tự đặt mật khẩu cho mình thì giữ phiên admin hiện tại; đặt cho người khác thu hồi mọi phiên của họ.
    except_session_id = getattr(request.state, "session_id", None) if actor.id == account_id else None
    try:
        await repository.set_password(
            account_id,
            password_hash,
            actor_role=actor.role,
            except_session_id=except_session_id,
            now=request.app.state.clock.now(),
        )
    except AdminAccountNotFound as exc:
        raise _not_found() from exc
    except AdminRoleForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"ok": True}


@router.post("/accounts/{account_id}/admin")
async def set_admin(
    account_id: int,
    payload: RoleRequest,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
) -> dict[str, bool]:
    try:
        await _repository(request).set_role(
            actor_id=actor.id,
            actor_role=actor.role,
            target_id=account_id,
            new_role=payload.resolved_role(),
        )
    except AdminAccountNotFound as exc:
        raise _not_found() from exc
    except AdminRoleForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AdminAccountProtected as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    return {"ok": True}


@router.delete("/accounts/{account_id}", status_code=204)
async def delete_account(
    account_id: int,
    request: Request,
    actor: Annotated[Account, Depends(require_admin_write)],
    purge_questions: bool = Query(default=False),
) -> Response:
    try:
        await _repository(request).delete(
            actor_id=actor.id,
            actor_role=actor.role,
            target_id=account_id,
            purge_questions=purge_questions,
        )
    except AdminAccountNotFound as exc:
        raise _not_found() from exc
    except AdminRoleForbidden as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except AdminAccountProtected as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    return Response(status_code=204)
