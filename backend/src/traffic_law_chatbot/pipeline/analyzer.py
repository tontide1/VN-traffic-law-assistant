"""Tầng `Analyzer`: Cổng vào (Jev/fallback) + trích địa chỉ + Rewriter có điều kiện (P3-02)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable, Sequence

from traffic_law_chatbot.config import MAX_QUESTION_CHARS, PipelineConfig, Settings
from traffic_law_chatbot.pipeline.legal_address import AliasMap, extract_legal_addresses
from traffic_law_chatbot.pipeline.types import AnalyzerOutput
from traffic_law_chatbot.providers.ports import (
    DecisionClient,
    GateResult,
    LLMClient,
    Message,
    Usage,
)

_REWRITER_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "queries": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 3,
        }
    },
    "required": ["queries"],
    "additionalProperties": False,
}
_COMPOUND_MARKERS = ("đồng thời", "ngoài ra", "bên cạnh đó")
_VUA_VUA = re.compile(r"\bvừa\b[^.!?]{0,80}\bvừa\b")
_LONG_COMPOUND_CHARS = 160
_JOINERS = re.compile(r"\b(và|hoặc|hay)\b")
# Chừa một khe nhỏ để timeout của Rewriter luôn nổ trước trần Analyzer.
_REWRITE_MARGIN_SECONDS = 0.05
_MIN_REWRITE_SECONDS = 0.05


class QuestionTooLongError(ValueError):
    """Câu hỏi vượt `MAX_QUESTION_CHARS`; tầng SSE phát `vuot_tran_do_dai`."""

    reason = "vuot_tran_do_dai"


def should_rewrite(question: str, history: Sequence[tuple[str, str]]) -> bool:
    """Rewriter chạy khi có lịch sử hoặc câu đơn lượt có dấu hiệu nhiều vế."""
    if history:
        return True
    lowered = question.casefold()
    if lowered.count("?") + lowered.count(";") >= 2:
        return True
    if _VUA_VUA.search(lowered):
        return True
    if any(marker in lowered for marker in _COMPOUND_MARKERS):
        return True
    return len(question) >= _LONG_COMPOUND_CHARS and "?" in question and bool(_JOINERS.search(lowered))


async def analyze_question(
    question: str,
    *,
    history: Sequence[tuple[str, str]],
    alias_map: AliasMap,
    decision_client: DecisionClient,
    llm_client: LLMClient,
    pipeline: PipelineConfig,
    settings: Settings,
    clock: Callable[[], float] = time.monotonic,
    timeout_seconds: float | None = None,
    on_gate: Callable[[GateResult], None] | None = None,
) -> AnalyzerOutput:
    if len(question) > MAX_QUESTION_CHARS:
        raise QuestionTooLongError(question)

    budget = pipeline.analyzer.timeout_seconds
    if timeout_seconds is not None:
        budget = min(budget, timeout_seconds)

    started = clock()
    gate = await decision_client.classify_gate(question)
    if on_gate is not None:
        # Ghi nhận chi phí ngay khi Gate xong để client huỷ giữa Rewriter vẫn quyết toán đủ.
        on_gate(gate)
    usage = gate.usage
    cost = gate.cost_usd
    cost_unknown = gate.cost_unknown

    addresses = ()
    queries: tuple[str, ...] = (question,)
    if gate.intent == "phap_luat":
        addresses = extract_legal_addresses(question, alias_map)
        if should_rewrite(question, history):
            rewrite_timeout = min(
                pipeline.rewriter.timeout_seconds,
                budget - (clock() - started) - _REWRITE_MARGIN_SECONDS,
            )
            if rewrite_timeout > _MIN_REWRITE_SECONDS:
                try:
                    async with asyncio.timeout(rewrite_timeout):
                        rewritten, rewrite_usage, rewrite_cost, rewrite_unknown = await _rewrite(
                            question,
                            history=history,
                            llm_client=llm_client,
                            settings=settings,
                            pipeline=pipeline,
                            timeout=rewrite_timeout,
                        )
                except TimeoutError:
                    rewritten, rewrite_usage, rewrite_cost, rewrite_unknown = (question,), Usage(), 0.0, False
                queries = rewritten
                usage = _add_usage(usage, rewrite_usage)
                cost += rewrite_cost
                cost_unknown = cost_unknown or rewrite_unknown

    return AnalyzerOutput(
        queries=queries,
        addresses=addresses,
        intent=gate.intent,
        usage=usage,
        cost_usd=cost,
        fallback_used=gate.fallback_used,
        cost_unknown=cost_unknown,
    )


async def _rewrite(
    question: str,
    *,
    history: Sequence[tuple[str, str]],
    llm_client: LLMClient,
    settings: Settings,
    pipeline: PipelineConfig,
    timeout: float,
) -> tuple[tuple[str, ...], Usage, float, bool]:
    system = Message(
        role="system",
        content=(
            "Viết lại câu hỏi pháp luật giao thông thành 1 đến 3 truy vấn tìm kiếm tiếng Việt "
            "ngắn gọn, giữ nguyên hành vi/loại phương tiện. Chỉ trả JSON đúng lược đồ."
        ),
    )
    messages: list[Message] = [system]
    for user_text, assistant_text in history:
        messages.append(Message(role="user", content=user_text))
        messages.append(Message(role="assistant", content=assistant_text))
    messages.append(Message(role="user", content=question))
    try:
        result = await llm_client.complete(
            messages,
            model=settings.rewriter_model,
            reasoning_effort="none",
            max_tokens=pipeline.rewriter.max_tokens,
            response_schema=_REWRITER_SCHEMA,
            timeout_seconds=timeout,
        )
    except Exception:
        return (question,), Usage(), 0.0, False

    queries = _parse_queries(result.text)
    if not queries:
        return (question,), result.usage, result.cost_usd, result.cost_unknown
    return queries, result.usage, result.cost_usd, result.cost_unknown


def _parse_queries(text: str) -> tuple[str, ...]:
    stripped = text.strip()
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end <= start:
        return ()
    try:
        parsed = json.loads(stripped[start : end + 1])
    except ValueError:
        return ()
    raw = parsed.get("queries") if isinstance(parsed, dict) else None
    if not isinstance(raw, list):
        return ()
    queries: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item.strip() not in queries:
            queries.append(item.strip())
        if len(queries) == 3:
            break
    return tuple(queries)


def _add_usage(left: Usage, right: Usage) -> Usage:
    return Usage(
        prompt_tokens=left.prompt_tokens + right.prompt_tokens,
        completion_tokens=left.completion_tokens + right.completion_tokens,
        cached_tokens=left.cached_tokens + right.cached_tokens,
        reasoning_tokens=left.reasoning_tokens + right.reasoning_tokens,
    )
