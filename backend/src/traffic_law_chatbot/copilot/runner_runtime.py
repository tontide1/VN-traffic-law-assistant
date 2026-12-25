from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.privacy import PostgresPrivacyStore, PrivacyGuard
from traffic_law_chatbot.copilot.runtime import CopilotRunContext
from traffic_law_chatbot.copilot.search import ExaSearchAdapter, OfficialSearchService, TavilySearchAdapter
from traffic_law_chatbot.copilot.tools import CopilotToolbox, DbDraftPolicy
from traffic_law_chatbot.db.app_settings import resolve_effective_settings
from traffic_law_chatbot.db.copilot_runs import save_tool_usage
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient
from traffic_law_chatbot.providers.ports import ToolLLMClient
from traffic_law_chatbot.security.clock import Clock


@dataclass(frozen=True, slots=True)
class RunnerRuntime:
    pool: AsyncConnectionPool
    settings: Settings
    pipeline: PipelineConfig
    clock: Clock
    llm: ToolLLMClient | None
    search: OfficialSearchService | None
    fetcher: ControlledFetcher | None
    http: httpx.AsyncClient | None
    evidence_dir: Path | str | None

    @asynccontextmanager
    async def open(self, context: CopilotRunContext) -> AsyncIterator[
        tuple[ToolLLMClient, CopilotBudgetGuard, PrivacyGuard, CopilotToolbox]
    ]:
        effective = self.settings
        if self.llm is None:
            try:
                effective = await resolve_effective_settings(self.pool, self.settings)
            except Exception:
                effective = self.settings
        async with AsyncExitStack() as stack:
            client = self.http
            llm, search, fetcher = self.llm, self.search, self.fetcher
            if llm is None or search is None or fetcher is None:
                if client is None:
                    client = await stack.enter_async_context(httpx.AsyncClient())
                llm = llm or OpenRouterLLMClient(client, effective)
                search = search or OfficialSearchService(
                    TavilySearchAdapter(client, effective.tavily_api_key.get_secret_value()),
                    ExaSearchAdapter(client, effective.exa_api_key.get_secret_value()),
                )
                fetcher = fetcher or ControlledFetcher(
                    client, evidence_dir=self.evidence_dir or effective.resolved_copilot_evidence_dir()
                )

            async def persist(usage: dict[str, int]) -> None:
                await save_tool_usage(self.pool, context.run_id, usage)

            usage = context.state.get("tool_usage", {})
            toolbox = CopilotToolbox(
                case_id=context.case_id, run_id=context.run_id, pool=self.pool, search_service=search,
                fetcher=fetcher, policy=DbDraftPolicy(self.pool), persist_usage=persist,
                search_calls_used=usage.get("search_calls", 0), fetch_calls_used=usage.get("fetch_calls", 0),
            )
            guard = CopilotBudgetGuard(self.pool, pipeline_config=self.pipeline, settings=effective, clock=self.clock)
            yield llm, guard, PrivacyGuard(PostgresPrivacyStore(self.pool)), toolbox
