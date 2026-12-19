"""Chính sách Jev rerank 2 tầng và ngân sách mềm cho `search_traffic_law` (ADR-0011).

Bảng quyết định: `mcp.allow_rerank AND has_effective_openrouter_key AND
(oauth_mode ? account.mcp_rerank_enabled : mcp.default_rerank)`. Mọi lời gọi đọc `DecisionClient`
hiện hành từ `app.state` để đổi khoá OpenRouter lúc chạy có hiệu lực ngay. Trước khi gửi
Jev, đặt giữ một lần trên `budget_days` theo ngày Việt Nam (bỏ qua nếu breaker mở) và
quyết toán đúng một lần, kể cả khi bị huỷ/timeout; lỗi/thiếu ngân sách luôn hạ về RRF.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import replace
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.db.budget import reserve, settle, today_in_timezone
from traffic_law_chatbot.mcp.execution import McpCallProgress
from traffic_law_chatbot.providers.ports import DecisionClient, RerankCandidate
from traffic_law_chatbot.retrieval.legal_search import SearchRerankOutcome
from traffic_law_chatbot.security.clock import Clock

LOGGER = logging.getLogger(__name__)
RERANK_DEGRADED_REASON = "rerank_khong_kha_dung"

_CANDIDATE_TEXTS_SQL = """
SELECT chunk_id, header, body
FROM chunks
WHERE chunk_id = ANY(%s)
"""


def has_effective_openrouter_key(decision_client: DecisionClient | None, settings: Settings) -> bool:
    """Client thật tự báo khoá hiệu lực; client tiêm (Fake) dựa vào khoá cấu hình."""
    if decision_client is None:
        return False
    probe = getattr(decision_client, "has_effective_key", None)
    if probe is not None:
        return bool(probe() if callable(probe) else probe)
    return bool(settings.openrouter_api_key.get_secret_value().strip())


def rerank_available(
    pipeline: PipelineConfig, settings: Settings, decision_client: DecisionClient | None
) -> bool:
    return pipeline.mcp.allow_rerank and has_effective_openrouter_key(decision_client, settings)


def rerank_enabled(
    pipeline: PipelineConfig,
    settings: Settings,
    decision_client: DecisionClient | None,
    *,
    account_rerank_enabled: bool | None = None,
) -> bool:
    if not rerank_available(pipeline, settings, decision_client):
        return False
    if settings.mcp_auth_mode == "oauth":
        # OAuth không kế thừa default_rerank; chỉ cờ bật riêng của tài khoản quyết định.
        return account_rerank_enabled is True
    return pipeline.mcp.default_rerank


def rerank_circuit_open(decision_client: DecisionClient | None) -> bool:
    if decision_client is None:
        return True
    probe = getattr(decision_client, "is_rerank_circuit_open", None)
    return bool(probe()) if callable(probe) else False


async def _settle_shielded(pool: AsyncConnectionPool, *, mcp_call_id: int, actual_cost_usd: float) -> None:
    """Quyết toán xong kể cả khi task bị huỷ giữa lúc ghi sổ."""
    task = asyncio.ensure_future(settle(pool, mcp_call_id=mcp_call_id, actual_cost_usd=actual_cost_usd))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                LOGGER.exception("quyết toán ngân sách MCP thất bại khi đang huỷ", exc_info=task.exception())
                break
        if task.done() and not task.cancelled() and task.exception() is not None:
            LOGGER.error("quyết toán ngân sách MCP thất bại", exc_info=task.exception())
        raise


class McpSearchReranker:
    """Rerank ứng viên bằng Jev khi được phép, có đặt giữ/quyết toán ngân sách dùng chung."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        settings: Settings,
        pipeline: PipelineConfig,
        decision_client: DecisionClient | None,
        clock: Clock,
        progress: McpCallProgress,
        enabled: bool,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._pipeline = pipeline
        self._decision_client = decision_client
        self._clock = clock
        self._progress = progress
        self._enabled = enabled

    async def rerank(
        self,
        question: str,
        candidates: Sequence[str],
        *,
        initial_degraded_reasons: Sequence[str] = (),
    ) -> SearchRerankOutcome:
        self._progress.degraded = bool(initial_degraded_reasons)
        unchanged = SearchRerankOutcome(candidates=tuple(candidates))
        if not candidates or not self._enabled or self._decision_client is None:
            return unchanged
        if rerank_circuit_open(self._decision_client):
            self._progress.degraded = True
            return replace(unchanged, degraded_reasons=(RERANK_DEGRADED_REASON,))
        call_id = self._progress.call_id
        if call_id is None:
            self._progress.degraded = True
            return replace(unchanged, degraded_reasons=(RERANK_DEGRADED_REASON,))

        texts = await self._candidate_texts(candidates)
        rerank_candidates = [
            RerankCandidate(chunk_id=chunk_id, text=texts.get(chunk_id, "")) for chunk_id in candidates
        ]
        reserve_amount = self._pipeline.budget.mcp_rerank_reserve_usd
        limit = min(self._settings.daily_budget_usd, self._settings.mcp_daily_budget_usd)
        day = today_in_timezone(self._clock, ZoneInfo(self._settings.app_timezone))
        try:
            reserved = await reserve(
                self._pool,
                mcp_call_id=call_id,
                day=day,
                amount_usd=reserve_amount,
                limit_usd=limit,
            )
        except Exception:
            LOGGER.exception("đặt giữ ngân sách MCP thất bại; giữ thứ tự RRF")
            self._progress.degraded = True
            return replace(unchanged, degraded_reasons=(RERANK_DEGRADED_REASON,))
        if not reserved:
            self._progress.degraded = True
            return replace(unchanged, degraded_reasons=(RERANK_DEGRADED_REASON,))

        # Đã gửi Jev: mọi nhánh sau đây đều quyết toán đúng một lần, phí chưa biết giữ dự phòng.
        self._progress.rerank_used = True
        self._progress.cost_usd = reserve_amount
        try:
            result = await self._decision_client.rerank(
                question,
                rerank_candidates,
                timeout_seconds=self._pipeline.rerank.timeout_seconds,
            )
        except asyncio.CancelledError:
            self._progress.degraded = True
            try:
                await _settle_shielded(self._pool, mcp_call_id=call_id, actual_cost_usd=reserve_amount)
            except asyncio.CancelledError:
                pass
            except Exception:
                LOGGER.exception("quyết toán ngân sách MCP khi huỷ thất bại")
            raise
        except Exception:
            LOGGER.warning("Jev rerank MCP lỗi; giữ thứ tự RRF", exc_info=True)
            self._progress.degraded = True
            try:
                await _settle_shielded(self._pool, mcp_call_id=call_id, actual_cost_usd=reserve_amount)
            except Exception:
                LOGGER.exception("quyết toán ngân sách MCP sau lỗi Jev thất bại")
            return replace(
                unchanged,
                degraded_reasons=(RERANK_DEGRADED_REASON,),
                rerank_used=True,
                cost_usd=reserve_amount,
            )

        actual_cost = max(float(result.cost_usd), 0.0)
        if result.cost_unknown:
            actual_cost = max(actual_cost, reserve_amount)
        try:
            await _settle_shielded(self._pool, mcp_call_id=call_id, actual_cost_usd=actual_cost)
        except Exception:
            LOGGER.exception("quyết toán ngân sách MCP thất bại")
        self._progress.cost_usd = actual_cost
        if len(result.scores) != len(candidates):
            self._progress.degraded = True
            return replace(
                unchanged,
                degraded_reasons=(RERANK_DEGRADED_REASON,),
                rerank_used=True,
                cost_usd=actual_cost,
            )
        order = {chunk_id: index for index, chunk_id in enumerate(candidates)}
        scored = list(zip(rerank_candidates, result.scores, strict=True))
        scored.sort(key=lambda item: (-item[1], order[item[0].chunk_id]))
        ordered = tuple(item[0].chunk_id for item in scored)
        self._progress.degraded = bool(initial_degraded_reasons)
        return SearchRerankOutcome(candidates=ordered, rerank_used=True, cost_usd=actual_cost)

    async def _candidate_texts(self, candidates: Sequence[str]) -> dict[str, str]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_CANDIDATE_TEXTS_SQL, (list(candidates),))
            rows = await cur.fetchall()
        return {str(row["chunk_id"]): f"{row['header']}\n{row['body']}" for row in rows}
