"""Endpoint `POST /api/chat`: preflight P4 rồi phát SSE theo hợp đồng `frontend/src/lib/sse.ts`.

Thứ tự preflight (spec §4): resolve account → validate câu hỏi → `TurnLease` (permit toàn cục +
slot principal) → quota → hội thoại → `begin_trace` → reserve budget → lịch sử → `stream_turn`.
Bốn bước quota → hội thoại → trace nằm trong khoá riêng của principal (đọc `clock.now()` trong
khoá) để hai lượt đồng thời không cùng vượt qua lần kiểm cuối; khoá nhả trước reserve/stream.

Chốt sổ (`settle → finalize_trace → save_turn`) là callback `on_finished` do `TurnLease` cung
cấp, nên `pipeline/graph.py` không còn phụ thuộc repository nào của tầng DB ứng dụng.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from traffic_law_chatbot.api.deps import enforce_origin, get_client_ip_hash, get_optional_account
from traffic_law_chatbot.api.turn_lease import (
    TraceEvent,
    TurnLease,
    TurnStreamingResponse,
)
from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.budget import DuplicateBudgetReservation, reserve, today_in_timezone
from traffic_law_chatbot.db.quota import check_guest_quota, check_user_quota
from traffic_law_chatbot.pipeline.graph import TurnDependencies, TurnRecorder, done_frame, stream_turn
from traffic_law_chatbot.pipeline.types import ChatContext, SseFrame
from traffic_law_chatbot.security.sessions import SESSION_COOKIE_NAME, cleared_session_cookie_header

LOGGER = logging.getLogger(__name__)

router = APIRouter(tags=["chat"], dependencies=[Depends(enforce_origin)])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

DATABASE_UNAVAILABLE_DETAIL = "database_khong_kha_dung"
QUOTA_EXCEEDED = {"detail": "vuot_han_muc", "code": "vuot_han_muc"}
SYSTEM_BUSY = {"detail": "he_thong_ban", "code": "he_thong_ban"}
INFRASTRUCTURE_ERROR_REASON = "loi_he_thong"
BUDGET_REFUSAL_REASON = "vuot_ngan_sach"


class ChatRequest(BaseModel):
    question: str
    history: list[tuple[str, str]] = Field(default_factory=list)
    conversation_id: int | None = None


def trim_history(history: list[tuple[str, str]], pipeline: PipelineConfig) -> tuple[tuple[str, str], ...]:
    """Cắt lịch sử theo `turn.history_*`: bỏ lượt cũ nhất trước, không trả 422."""
    turn_max = pipeline.turn.history_turn_max_chars
    trimmed = [(question[:turn_max], answer[:turn_max]) for question, answer in history]
    trimmed = trimmed[-pipeline.turn.history_turns :]
    total_max = pipeline.turn.history_max_chars

    while len(trimmed) > 1 and sum(len(question) + len(answer) for question, answer in trimmed) > total_max:
        trimmed.pop(0)

    if trimmed:
        question, answer = trimmed[0]
        while len(question) + len(answer) > total_max:
            if len(question) >= len(answer) and question:
                question = question[1:]
            elif answer:
                answer = answer[1:]
            else:
                break
        trimmed[0] = (question, answer)
    return tuple(trimmed)


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    request: Request,
    account: Annotated[Account | None, Depends(get_optional_account)],
) -> Response:
    state = request.app.state
    pipeline: PipelineConfig = state.pipeline
    question = payload.question
    cookie_headers = _cleared_cookie_headers(request, account)

    if not question.strip():
        raise HTTPException(status_code=422, detail="cau_hoi_rong", headers=cookie_headers or None)
    if len(question) > pipeline.turn.question_payload_max_chars:
        raise HTTPException(status_code=422, detail="cau_hoi_qua_dai", headers=cookie_headers or None)

    ip_hash = get_client_ip_hash(request)
    principal = f"account:{account.id}" if account is not None else f"ip:{ip_hash}"
    lease = TurnLease(
        semaphore=state.chat_semaphore,
        principal_limits=state.chat_principal_limits,
        principal_key=principal,
        pool=state.db_pool,
        trace_repository=state.trace_repository,
        conversation_repository=state.conversation_repository,
        question=question,
    )

    try:
        if not await lease.acquire():
            await lease.abort()
            return JSONResponse(status_code=429, content=SYSTEM_BUSY, headers=cookie_headers or None)

        async with state.chat_principal_limits.quota_lock(principal):
            allowed = await _within_quota(state, account=account, ip_hash=ip_hash)
            if allowed:
                conversation_id, created = await _resolve_conversation(
                    state,
                    account=account,
                    requested_id=payload.conversation_id,
                    question=question,
                )
                lease.attach_conversation(conversation_id, created=created)
                lease.attach_trace(
                    await _begin_trace(
                        state,
                        question=question,
                        account=account,
                        conversation_id=conversation_id,
                        ip_hash=ip_hash,
                    )
                )
        if not allowed:
            await lease.abort()
            return JSONResponse(status_code=429, content=QUOTA_EXCEEDED, headers=cookie_headers or None)

        if not await _reserve_budget(state, lease):
            return await _budget_refusal_response(state, lease, cookie_headers=cookie_headers)

        history = await _turn_history(
            state,
            account=account,
            conversation_id=lease.conversation_id,
            payload=payload,
        )
        return TurnStreamingResponse(
            _sse_frames(
                question=question,
                context=ChatContext(conversation_id=lease.conversation_id, history=history),
                dependencies=_dependencies(state, pipeline),
                lease=lease,
                on_finished=lease.finalize_turn,
            ),
            media_type="text/event-stream",
            headers={**SSE_HEADERS, **cookie_headers},
            lease=lease,
        )
    except BaseException as exc:
        await lease.abort(reason=_abort_reason(exc))
        if isinstance(exc, HTTPException) and cookie_headers:
            exc.headers = {**(exc.headers or {}), **cookie_headers}
        raise


def _abort_reason(exc: BaseException) -> str:
    """503 (hạ tầng) không bị tính vào hạn mức; mọi nhánh còn lại coi như client bỏ lượt."""
    if isinstance(exc, HTTPException) and exc.status_code == 503:
        return INFRASTRUCTURE_ERROR_REASON
    return "client_cancelled"


def _cleared_cookie_headers(request: Request, account: Account | None) -> dict[str, str]:
    """Cookie sai/hết hạn: coi như khách và xoá cookie ngay trên response của lượt này."""
    settings: Settings = request.app.state.settings
    if account is not None or not request.cookies.get(SESSION_COOKIE_NAME):
        return {}
    return {"set-cookie": cleared_session_cookie_header(settings)}


def _dependencies(state, pipeline: PipelineConfig) -> TurnDependencies:
    return TurnDependencies(
        settings=state.settings,
        pipeline=pipeline,
        pool=state.db_pool,
        document_search=state.document_search,
        vector_store=state.vector_store,
        decision_client=state.decision_client,
        llm_client=state.llm_client,
        embedding_client=state.embedding_client,
        alias_map=state.doc_aliases,
    )


async def _within_quota(state, *, account: Account | None, ip_hash: str) -> bool:
    settings: Settings = state.settings
    now = state.clock.now()
    try:
        if account is None:
            decision = await check_guest_quota(state.db_pool, ip_hash=ip_hash, now=now, settings=settings)
        else:
            decision = await check_user_quota(
                state.db_pool,
                account_id=account.id,
                now=now,
                tz=ZoneInfo(settings.app_timezone),
                settings=settings,
            )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc
    return decision.allowed


async def _resolve_conversation(
    state,
    *,
    account: Account | None,
    requested_id: int | None,
    question: str,
) -> tuple[int | None, bool]:
    """Guest bỏ qua `conversation_id` client; user chỉ dùng hội thoại mình sở hữu, còn lại tạo mới."""
    if account is None:
        return None, False
    repository = state.conversation_repository
    try:
        if requested_id is not None and await repository.get_owned(requested_id, account.id) is not None:
            return requested_id, False
        return await repository.create(account.id, title=question), True
    except Exception as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc


async def _begin_trace(
    state,
    *,
    question: str,
    account: Account | None,
    conversation_id: int | None,
    ip_hash: str,
) -> int:
    try:
        return await state.trace_repository.begin_trace(
            question=question,
            account_id=account.id if account is not None else None,
            conversation_id=conversation_id,
            client_ip_hash=ip_hash,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc


async def _reserve_budget(state, lease: TurnLease) -> bool:
    """Đặt giữ trước mọi lệnh gọi model; lỗi DB và đặt giữ trùng đều fail-closed 503.

    `DuplicateBudgetReservation` là lỗi preflight, **không** phải budget refusal: không retry và
    không quyết toán khoản đặt giữ mà lượt này không sở hữu.
    """
    settings: Settings = state.settings
    pipeline: PipelineConfig = state.pipeline
    day = today_in_timezone(state.clock, ZoneInfo(settings.app_timezone))
    amount = pipeline.budget.turn_cost_reserve_usd
    try:
        reserved = await reserve(
            state.db_pool,
            trace_id=lease.trace_id,
            day=day,
            amount_usd=amount,
            limit_usd=settings.daily_budget_usd,
        )
    except DuplicateBudgetReservation as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc
    if reserved:
        lease.attach_reservation(amount_usd=amount, day=day)
    return reserved


async def _budget_refusal_response(state, lease: TurnLease, *, cookie_headers: dict[str, str]) -> Response:
    """Hết ngân sách: `refusal` + `done` (status `budget`), trace và lượt được lưu trước khi stream."""
    frames = budget_frames(lease.trace_id, lease.conversation_id)
    events: list[TraceEvent] = [(frame.event, frame.data) for frame in frames]
    await lease.finalize_budget(events, reason=BUDGET_REFUSAL_REASON)
    return TurnStreamingResponse(
        _frame_stream(frames),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, **cookie_headers},
        lease=lease,
    )


async def _turn_history(
    state,
    *,
    account: Account | None,
    conversation_id: int | None,
    payload: ChatRequest,
) -> tuple[tuple[str, str], ...]:
    """User đăng nhập luôn đọc lịch sử từ DB (bỏ `history` client); guest dùng `history` client."""
    pipeline: PipelineConfig = state.pipeline
    if account is None or conversation_id is None:
        return trim_history(payload.history, pipeline)
    try:
        stored = await state.conversation_repository.load_history(conversation_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=DATABASE_UNAVAILABLE_DETAIL) from exc
    return trim_history(stored, pipeline)


def budget_frames(trace_id: int, conversation_id: int | None) -> list[SseFrame]:
    """Hai frame của nhánh Budget Guard: không có frame `analyzing`/`error` nào chen vào."""
    return [
        SseFrame(event="refusal", data={"text": "", "status": "budget", "reason": BUDGET_REFUSAL_REASON}),
        done_frame("budget", trace_id, conversation_id),
    ]


def _encode(frame: SseFrame) -> str:
    data = json.dumps(frame.data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {frame.event}\ndata: {data}\n\n"


async def _frame_stream(frames: list[SseFrame]) -> AsyncIterator[str]:
    for frame in frames:
        yield _encode(frame)


async def _sse_frames(
    *,
    question: str,
    context: ChatContext,
    dependencies: TurnDependencies,
    lease: TurnLease,
    on_finished: Callable[[TurnRecorder, str, str | None], Awaitable[None]],
) -> AsyncIterator[str]:
    # Đánh dấu trước khi lấy frame đầu tiên: từ đây lease không được tự chốt sổ hộ finalizer.
    lease.mark_started()
    async with aclosing(
        stream_turn(
            question=question,
            context=context,
            dependencies=dependencies,
            trace_id=lease.trace_id,
            on_finished=on_finished,
        )
    ) as frames:
        async for frame in frames:
            yield _encode(frame)


__all__ = ["ChatRequest", "budget_frames", "router", "trim_history"]
