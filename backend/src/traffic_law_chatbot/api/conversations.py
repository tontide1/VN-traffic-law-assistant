"""Endpoint `/api/conversations*`: danh sách, tìm kiếm không dấu và replay lượt (P4-03).

Hợp đồng wire: `frontend/src/lib/account.ts` (`fetchConversations`, `searchConversations`,
`fetchTurns`). Khách không có phiên nhận 401; hội thoại của account khác và id không tồn tại
đều trả 404 để không lộ sự tồn tại của dữ liệu người khác.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from traffic_law_chatbot.api.deps import require_account
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.conversations import (
    ConversationMatch,
    ConversationRow,
    MatchField,
    SearchHit,
    TurnReplay,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])

SEARCH_MIN_CHARS = 2
CONVERSATION_NOT_FOUND_DETAIL = "Không tìm thấy hội thoại"


class ConversationOut(BaseModel):
    id: int
    title: str
    updated_at: datetime


class ConversationMatchOut(BaseModel):
    field: MatchField
    content: str
    trace_id: int | None


class ConversationSearchHitOut(ConversationOut):
    match: ConversationMatchOut


class ConversationTurnOut(BaseModel):
    question: str
    payload: dict[str, Any]


def _conversation_out(row: ConversationRow) -> ConversationOut:
    return ConversationOut(id=row.id, title=row.title, updated_at=row.updated_at)


def _match_out(match: ConversationMatch) -> ConversationMatchOut:
    return ConversationMatchOut(field=match.field, content=match.content, trace_id=match.trace_id)


def _search_hit_out(hit: SearchHit) -> ConversationSearchHitOut:
    return ConversationSearchHitOut(
        id=hit.id,
        title=hit.title,
        updated_at=hit.updated_at,
        match=_match_out(hit.match),
    )


def _turn_out(turn: TurnReplay) -> ConversationTurnOut:
    return ConversationTurnOut(question=turn.question, payload=turn.payload)


@router.get("", response_model=list[ConversationOut | ConversationSearchHitOut])
async def list_or_search_conversations(
    request: Request,
    account: Annotated[Account, Depends(require_account)],
    q: Annotated[str | None, Query()] = None,
) -> list[ConversationOut] | list[ConversationSearchHitOut]:
    """Không có `q` (hoặc rỗng) → danh sách; `q` sau trim dưới 2 ký tự → rỗng; còn lại → tìm kiếm."""
    repository = request.app.state.conversation_repository
    trimmed = (q or "").strip()
    if not trimmed:
        return [_conversation_out(row) for row in await repository.list_for_account(account.id)]
    if len(trimmed) < SEARCH_MIN_CHARS:
        return []
    return [_search_hit_out(hit) for hit in await repository.search(account.id, trimmed)]


@router.get("/{conversation_id}", response_model=list[ConversationTurnOut])
async def get_conversation(
    conversation_id: int,
    request: Request,
    account: Annotated[Account, Depends(require_account)],
) -> list[ConversationTurnOut]:
    """Các lượt theo thứ tự phát ra, kèm `payload.events` để frontend replay nguyên trạng."""
    repository = request.app.state.conversation_repository
    if await repository.get_owned(conversation_id, account.id) is None:
        raise HTTPException(status_code=404, detail=CONVERSATION_NOT_FOUND_DETAIL)
    return [_turn_out(turn) for turn in await repository.load_replay(conversation_id)]
