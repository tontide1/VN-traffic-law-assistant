"""Concrete `CopilotEngineRunner` cho nhánh Bounded Agent (Ticket 07).

Nối trực tiếp lõi thật của Ticket 02/03/04/05: `EvidencePolicy`, `PrivacyGuard`,
`CopilotBudgetGuard`, `CopilotToolbox`, `ControlledFetcher`, `OfficialSearchService` và
`CopilotRunEmitter`. Chỉ provider LLM và mạng (Search/Fetcher HTTP) được thay bằng fake
trong test; production dùng `OpenRouterLLMClient.complete_with_tools`.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.copilot.agent_graph import (
    AgentDependencies,
    AgentLimits,
    AgentRunRequest,
    evaluate_case_draft,
    run_agent_graph,
)
from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.privacy import PostgresPrivacyStore, PrivacyGuard
from traffic_law_chatbot.copilot.runtime import (
    CopilotEngineResult,
    CopilotRunContext,
)
from traffic_law_chatbot.copilot.search import (
    ExaSearchAdapter,
    OfficialSearchService,
    TavilySearchAdapter,
)
from traffic_law_chatbot.copilot.tools import CopilotToolbox
from traffic_law_chatbot.copilot.types import PolicyResult
from traffic_law_chatbot.db.app_settings import resolve_effective_settings
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient
from traffic_law_chatbot.providers.ports import ToolLLMClient
from traffic_law_chatbot.security.clock import Clock


class _DbDraftPolicy:
    """Adapter tối thiểu cho `CopilotToolbox.DraftPolicyPort` dùng `EvidencePolicy` thật."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def evaluate_draft(self, *, case_id: int, draft: Mapping[str, object] | Any) -> PolicyResult:
        return await evaluate_case_draft(self._pool, case_id, draft)


def _limits_from_config(pipeline: PipelineConfig) -> AgentLimits:
    copilot = pipeline.copilot
    return AgentLimits(
        max_steps=copilot.max_steps,
        max_tool_calls_per_turn=copilot.max_tool_calls_per_turn,
        max_total_tool_calls_per_run=copilot.max_total_tool_calls_per_run,
        run_deadline_seconds=copilot.run_deadline_seconds,
        max_tokens=copilot.max_tokens_agent,
    )


class AgentEngineRunner:
    """`CopilotEngineRunner` thật cho `engine_mode="agent"`."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        settings: Settings,
        pipeline_config: PipelineConfig,
        clock: Clock,
        limits: AgentLimits | None = None,
        llm: ToolLLMClient | None = None,
        search_service: OfficialSearchService | None = None,
        fetcher: ControlledFetcher | None = None,
        http_client: httpx.AsyncClient | None = None,
        evidence_dir: Path | str | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._pipeline = pipeline_config
        self._clock = clock
        self._limits = limits or _limits_from_config(pipeline_config)
        self._llm = llm
        self._search_service = search_service
        self._fetcher = fetcher
        self._http_client = http_client
        self._evidence_dir = Path(evidence_dir) if evidence_dir is not None else None
        self._monotonic = monotonic_clock

    async def _effective_settings(self, *, need_llm: bool) -> Settings:
        if not need_llm:
            return self._settings
        try:
            return await resolve_effective_settings(self._pool, self._settings)
        except Exception:
            return self._settings

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        if context.engine_mode != "agent":
            return CopilotEngineResult(
                status="error",
                state=context.state,
                error_message="Runner Agent chỉ nhận engine_mode='agent'",
            )
        need_llm = self._llm is None
        effective = await self._effective_settings(need_llm=need_llm)
        llm = self._llm
        search_service = self._search_service
        fetcher = self._fetcher
        owned_client: httpx.AsyncClient | None = None
        client = self._http_client
        try:
            if (llm is None or search_service is None or fetcher is None) and client is None:
                client = httpx.AsyncClient()
                owned_client = client
            if llm is None:
                llm = OpenRouterLLMClient(client, effective)  # type: ignore[arg-type]
            if search_service is None:
                search_service = OfficialSearchService(
                    TavilySearchAdapter(client, effective.tavily_api_key.get_secret_value()),  # type: ignore[arg-type]
                    ExaSearchAdapter(client, effective.exa_api_key.get_secret_value()),  # type: ignore[arg-type]
                )
            if fetcher is None:
                evidence_dir = self._evidence_dir or effective.resolved_copilot_evidence_dir()
                fetcher = ControlledFetcher(client, evidence_dir=evidence_dir)  # type: ignore[arg-type]

            guard = CopilotBudgetGuard(
                self._pool,
                pipeline_config=self._pipeline,
                settings=effective,
                clock=self._clock,
            )
            privacy = PrivacyGuard(PostgresPrivacyStore(self._pool))
            toolbox = CopilotToolbox(
                case_id=context.case_id,
                run_id=context.run_id,
                pool=self._pool,
                search_service=search_service,
                fetcher=fetcher,
                policy=_DbDraftPolicy(self._pool),
            )
            deps = AgentDependencies(
                pool=self._pool,
                llm=llm,
                budget=guard,
                toolbox=toolbox,
                privacy=privacy,
                emitter=context.emitter,
                provider_routing=guard.default_provider_routing(),
                model=effective.copilot_model,
                clock=self._monotonic,
                cancel_event=context.cancel_event,
            )
            outcome = await run_agent_graph(
                AgentRunRequest(
                    case_id=context.case_id,
                    run_id=context.run_id,
                    limits=self._limits,
                    resume_state=context.state or None,
                ),
                deps,
            )
            return CopilotEngineResult(
                status=outcome.status,
                state=outcome.state_json,
                draft=outcome.draft,
                cost_usd=outcome.cost_usd,
                cost_unknown=outcome.cost_unknown,
                step_count=outcome.step_count,
                tool_call_count=outcome.tool_calls_total,
            )
        finally:
            if owned_client is not None:
                await owned_client.aclose()


def build_agent_runner(
    *,
    pool: AsyncConnectionPool,
    settings: Settings,
    pipeline_config: PipelineConfig,
    clock: Clock,
    limits: AgentLimits | None = None,
    llm: ToolLLMClient | None = None,
    search_service: OfficialSearchService | None = None,
    fetcher: ControlledFetcher | None = None,
    http_client: httpx.AsyncClient | None = None,
    evidence_dir: Path | str | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> AgentEngineRunner:
    """Factory để coordinator nối vào `create_app(copilot_runners={'agent': ...})`.

    Khi `llm`/`search_service`/`fetcher` bị bỏ trống, runner tự dựng phần thiếu khi bắt đầu
    mỗi run (dùng `http_client` được tiêm nếu có, nếu không tạo và đóng client tạm cho riêng
    run đó). Production có thể truyền sẵn `app.state.http_client` và client OpenRouter đã
    phân giải khoá DB; test truyền fake provider/mạng qua các tham số tương ứng.
    """
    return AgentEngineRunner(
        pool=pool,
        settings=settings,
        pipeline_config=pipeline_config,
        clock=clock,
        limits=limits,
        llm=llm,
        search_service=search_service,
        fetcher=fetcher,
        http_client=http_client,
        evidence_dir=evidence_dir,
        monotonic_clock=monotonic_clock,
    )
