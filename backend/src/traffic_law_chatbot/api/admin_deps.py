"""Dependency quản trị dùng chung cho các route `/api/admin/*` (P5-01)."""

from __future__ import annotations

from fastapi import HTTPException, Request

from traffic_law_chatbot.api.deps import ACCOUNT_LOCKED_DETAIL, enforce_origin
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.security.sessions import (
    ADMIN_COOKIE_NAME,
    ADMIN_SCOPE,
    cleared_admin_cookie_header,
    hash_session_token,
)

ADMIN_REQUIRED_DETAIL = "Chỉ admin được truy cập"
ADMIN_NOT_LOGGED_IN_DETAIL = "Chưa đăng nhập"
X_REQUESTED_WITH_DETAIL = "Thiếu header X-Requested-With: XMLHttpRequest"


async def require_admin(request: Request) -> Account:
    """Phiên `scope='admin'` còn hạn và role hiện tại trong DB vẫn là admin.

    Đọc lại tài khoản từ DB qua phiên nên hạ quyền/khoá có hiệu lực ngay.
    Gắn session vào `request.state.session_id` như luồng người dùng ở `api/deps.py`.
    """
    token = request.cookies.get(ADMIN_COOKIE_NAME)
    state = request.app.state
    found = None
    if token:
        found = await state.session_repository.find_account(
            hash_session_token(token),
            ADMIN_SCOPE,
            now=state.clock.now(),
        )
    if found is None:
        raise HTTPException(
            status_code=401,
            detail=ADMIN_NOT_LOGGED_IN_DETAIL,
            headers={"set-cookie": cleared_admin_cookie_header(state.settings)},
        )
    account = found.account
    if account.locked:
        raise HTTPException(status_code=403, detail=ACCOUNT_LOCKED_DETAIL)
    if not account.is_admin:
        raise HTTPException(status_code=403, detail=ADMIN_REQUIRED_DETAIL)
    request.state.account = account
    request.state.session_id = found.session_id
    return account


async def require_admin_write(request: Request) -> Account:
    """Như `require_admin` cho lệnh ghi: thêm Origin/Referer và header CSRF."""
    enforce_origin(request)
    if request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(status_code=403, detail=X_REQUESTED_WITH_DETAIL)
    return await require_admin(request)
