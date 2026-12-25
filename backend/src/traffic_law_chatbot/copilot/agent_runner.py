"""Concrete `CopilotEngineRunner` cho nhánh Bounded Agent (Ticket 07).

Nối trực tiếp lõi thật của Ticket 02/03/04/05: `EvidencePolicy`, `PrivacyGuard`,
`CopilotBudgetGuard`, `CopilotToolbox`, `ControlledFetcher`, `OfficialSearchService` và
`CopilotRunEmitter`. Chỉ provider LLM và mạng (Search/Fetcher HTTP) được thay bằng fake
trong test; production dùng `OpenRouterLLMClient.complete_with_tools`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import httpx
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.copilot.agent_graph import (
    AgentDependencies,
    AgentLimits,
    AgentRunRequest,
    agent_limits,
    run_agent_graph,
)
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.runner_runtime import RunnerRuntime
from traffic_law_chatbot.copilot.runtime import (
    CopilotEngineResult,
    CopilotRunContext,
)
from traffic_law_chatbot.copilot.search import (
    OfficialSearchService,
)
from traffic_law_chatbot.providers.ports import ToolLLMClient
from traffic_law_chatbot.security.clock import Clock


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
        self._runtime = RunnerRuntime(
            pool, settings, pipeline_config, clock, llm, search_service, fetcher, http_client, evidence_dir
        )
        self._pool = pool
        self._limits = limits or agent_limits(pipeline_config)
        self._monotonic = monotonic_clock

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        if context.engine_mode != "agent":
            return CopilotEngineResult(
                status="error",
                state=context.state,
                error_message="Runner Agent chỉ nhận engine_mode='agent'",
            )
        async with self._runtime.open(context) as (llm, guard, privacy, toolbox):
            deps = AgentDependencies(
                pool=self._pool,
                llm=llm,
                budget=guard,
                toolbox=toolbox,
                privacy=privacy,
                emitter=context.emitter,
                provider_routing=guard.default_provider_routing(),
                model=guard.configured_model,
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
