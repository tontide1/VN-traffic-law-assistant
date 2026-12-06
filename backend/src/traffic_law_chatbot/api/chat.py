"""Endpoint `POST /api/chat` phát SSE theo hợp đồng `frontend/src/lib/sse.ts` (P3-08)."""

from __future__ import annotations

import json
from contextlib import aclosing

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from traffic_law_chatbot.config import PipelineConfig
from traffic_law_chatbot.pipeline.graph import TurnDependencies, stream_turn
from traffic_law_chatbot.pipeline.types import ChatContext

router = APIRouter(tags=["chat"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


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
async def chat(payload: ChatRequest, request: Request) -> StreamingResponse:
    state = request.app.state
    pipeline: PipelineConfig = state.pipeline
    question = payload.question

    if not question.strip():
        raise HTTPException(status_code=422, detail="cau_hoi_rong")
    if len(question) > pipeline.turn.question_payload_max_chars:
        raise HTTPException(status_code=422, detail="cau_hoi_qua_dai")

    dependencies = TurnDependencies(
        settings=state.settings,
        pipeline=pipeline,
        pool=state.db_pool,
        document_search=state.document_search,
        vector_store=state.vector_store,
        decision_client=state.decision_client,
        llm_client=state.llm_client,
        embedding_client=state.embedding_client,
        alias_map=state.doc_aliases,
        traces=state.trace_repository,
    )
    history = trim_history(payload.history, pipeline)
    conversation_id = payload.conversation_id
    if conversation_id is not None:
        try:
            exists = await dependencies.traces.conversation_exists(conversation_id)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="database_khong_kha_dung") from exc
        if not exists:
            # Client giữ id của hội thoại đã xoá: tiếp tục như khách thay vì biến input
            # lỗi thành 503 hạ tầng hoặc gắn trace vào hội thoại không tồn tại.
            conversation_id = None
    context = ChatContext(conversation_id=conversation_id, history=history)

    try:
        trace_id = await dependencies.traces.begin_trace(
            question=question,
            conversation_id=conversation_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database_khong_kha_dung") from exc

    return StreamingResponse(
        _sse_frames(question, context, dependencies, trace_id),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


async def _sse_frames(
    question: str,
    context: ChatContext,
    dependencies: TurnDependencies,
    trace_id: int,
):
    async with aclosing(
        stream_turn(question=question, context=context, dependencies=dependencies, trace_id=trace_id)
    ) as frames:
        async for frame in frames:
            data = json.dumps(frame.data, ensure_ascii=False, separators=(",", ":"))
            yield f"event: {frame.event}\ndata: {data}\n\n"


__all__ = ["ChatRequest", "router", "trim_history"]
