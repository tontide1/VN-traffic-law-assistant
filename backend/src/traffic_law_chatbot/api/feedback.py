"""Endpoint `POST /api/feedback` và `POST /api/citation-reports` (hợp đồng frontend/src/lib/sse.ts)."""

from __future__ import annotations

import hmac
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from traffic_law_chatbot.api.auth import RATE_LIMITED_CODE, RATE_LIMITED_DETAIL
from traffic_law_chatbot.api.deps import enforce_origin, get_client_ip_hash, get_optional_account
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.feedback import (
    DuplicateCitationReport,
    TraceAccess,
    chunk_exists,
    insert_citation_report,
    load_trace_access,
    upsert_feedback,
)

router = APIRouter(tags=["feedback"], dependencies=[Depends(enforce_origin)])

TRACE_NOT_FOUND_DETAIL = "trace_khong_ton_tai"
NOT_OWNER_DETAIL = "khong_co_quyen"
DUPLICATE_REPORT_DETAIL = "da_bao_loi"
NOTE_MAX_CHARS = 1000
CHUNK_ID_MAX_CHARS = 200
# Hai endpoint dùng chung một ngưỡng theo principal để một trace không bị spam báo lỗi.
WRITE_RATE_LIMIT = 30
WRITE_RATE_WINDOW = timedelta(minutes=10)


class FeedbackRequest(BaseModel):
    trace_id: int = Field(gt=0, strict=True)
    rating: Literal[1, -1]
    note: str | None = Field(default=None, max_length=NOTE_MAX_CHARS)

    @field_validator("rating", mode="before")
    @classmethod
    def require_integer_rating(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("rating phải là số nguyên 1 hoặc -1")
        return value


class CitationReportRequest(BaseModel):
    trace_id: int = Field(gt=0, strict=True)
    chunk_id: str = Field(min_length=1, max_length=CHUNK_ID_MAX_CHARS)
    reason: Literal["sai_so_hieu", "sai_dieu_khoan", "noi_dung_lech", "het_hieu_luc"]
    note: str | None = Field(default=None, max_length=NOTE_MAX_CHARS)


def _rate_limited() -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"detail": RATE_LIMITED_DETAIL, "code": RATE_LIMITED_CODE},
    )


def _normalize_note(note: str | None) -> str | None:
    stripped = (note or "").strip()
    return stripped or None


def _can_write(access: TraceAccess, *, account: Account | None, client_ip_hash: str) -> bool:
    """Trace của account chỉ chủ account ghi được; trace khách phải khớp IP hash đã lưu."""
    if access.account_id is not None:
        return account is not None and account.id == access.account_id
    stored = access.client_ip_hash
    if stored is None:
        # Trace khách thiếu hash: không có căn cứ nào để cấp quyền ghi.
        return False
    return hmac.compare_digest(stored, client_ip_hash)


async def _authorize(request: Request, account: Account | None, trace_id: int) -> None:
    access = await load_trace_access(request.app.state.db_pool, trace_id)
    if access is None:
        raise HTTPException(status_code=404, detail=TRACE_NOT_FOUND_DETAIL)
    if not _can_write(access, account=account, client_ip_hash=get_client_ip_hash(request)):
        raise HTTPException(status_code=403, detail=NOT_OWNER_DETAIL)


def _consume_quota(request: Request, account: Account | None) -> JSONResponse | None:
    """Chiếm một lượt **trước** khi ghi; lượt đã dùng không được trả lại dù ghi thành công."""
    if account is not None:
        key = f"trace-write:account:{account.id}"
    else:
        key = f"trace-write:guest:{get_client_ip_hash(request)}"
    if request.app.state.rate_limiter.reserve(key, WRITE_RATE_LIMIT, WRITE_RATE_WINDOW) is None:
        return _rate_limited()
    return None


@router.post("/feedback", status_code=204)
async def create_feedback(
    payload: FeedbackRequest,
    request: Request,
    account: Annotated[Account | None, Depends(get_optional_account)],
) -> Response:
    limited = _consume_quota(request, account)
    if limited is not None:
        return limited
    await _authorize(request, account, payload.trace_id)
    await upsert_feedback(
        request.app.state.db_pool,
        trace_id=payload.trace_id,
        account_id=account.id if account is not None else None,
        rating=payload.rating,
        note=_normalize_note(payload.note),
    )
    return Response(status_code=204)


@router.post("/citation-reports", status_code=204)
async def create_citation_report(
    payload: CitationReportRequest,
    request: Request,
    account: Annotated[Account | None, Depends(get_optional_account)],
) -> Response:
    limited = _consume_quota(request, account)
    if limited is not None:
        return limited
    await _authorize(request, account, payload.trace_id)
    pool = request.app.state.db_pool
    if not await chunk_exists(pool, payload.chunk_id):
        raise HTTPException(status_code=422, detail="chunk_khong_ton_tai")
    try:
        await insert_citation_report(
            pool,
            trace_id=payload.trace_id,
            chunk_id=payload.chunk_id,
            reason=payload.reason,
            note=_normalize_note(payload.note),
        )
    except DuplicateCitationReport as exc:
        raise HTTPException(status_code=409, detail=DUPLICATE_REPORT_DETAIL) from exc
    return Response(status_code=204)
