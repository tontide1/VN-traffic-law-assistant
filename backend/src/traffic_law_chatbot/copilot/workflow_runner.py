"""Composition `CopilotEngineRunner` cho Nhánh A (Ticket 06).

Nối các lõi thật Ticket 02/03/04/05: `EvidencePolicy.evaluate_draft`,
`PrivacyGuard`, `CopilotBudgetGuard`, `CopilotToolbox` + `DbDraftPolicy`,
`ControlledFetcher`, `OfficialSearchService` và `CopilotRunManager`. Mọi thành phần
được dựng lại cho từng run để không rò trạng thái quota/guard giữa các hồ sơ; chỉ
provider LLM và mạng (Search/Fetcher) được thay bằng fake ở ranh giới test.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

import httpx
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.copilot import evidence_policy
from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.privacy import PostgresPrivacyStore, PrivacyGuard
from traffic_law_chatbot.copilot.runtime import CopilotEngineResult, CopilotRunContext
from traffic_law_chatbot.copilot.search import (
    ExaSearchAdapter,
    OfficialSearchService,
    TavilySearchAdapter,
)
from traffic_law_chatbot.copilot.tools import CopilotToolbox, DbDraftPolicy
from traffic_law_chatbot.copilot.workflow_graph import (
    BudgetGuardWorkflowBudget,
    OpenRouterWorkflowLLM,
    ToolboxWorkflowTools,
    WorkflowEngine,
    WorkflowEngineResult,
    WorkflowPrivacy,
)
from traffic_law_chatbot.db.app_settings import resolve_effective_settings
from traffic_law_chatbot.db.copilot_evidence import add_evidence
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient
from traffic_law_chatbot.providers.ports import ToolLLMClient
from traffic_law_chatbot.security.clock import Clock

BlockedSourceRecorder = Callable[..., Awaitable[Mapping[str, object]]]


async def persist_blocked_source(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    run_id: int,
    url: str,
    code: str = "source_blocked_waf",
) -> dict[str, object]:
    """Ghi bền vững nguồn Tầng 3 bị chặn (không HTTP) vào `copilot_evidences`."""
    record = await add_evidence(
        pool,
        case_id=int(case_id),
        run_id=int(run_id),
        source_origin="fetcher",
        evidence_kind="blocked_or_unreadable",
        facts=[],
        url=url,
        excerpt_text=code,
    )
    return {
        "evidence_id": int(record.id),
        "id": int(record.id),
        "case_id": int(case_id),
        "run_id": int(run_id),
        "source_origin": "fetcher",
        "evidence_kind": "blocked_or_unreadable",
        "url": url,
        "excerpt_text": code,
        "facts": [],
        "facts_json": [],
        "error": code,
        "error_code": code,
        "blocked_reason": code,
    }


def build_blocked_source_recorder(pool: AsyncConnectionPool) -> BlockedSourceRecorder:
    """Callback `record_blocked_source` dùng chung cho `ToolboxWorkflowTools`."""

    async def record(*, case_id: int, run_id: int, url: str, code: str) -> Mapping[str, object]:
        return await persist_blocked_source(
            pool,
            case_id=case_id,
            run_id=run_id,
            url=url,
            code=code,
        )

    return record


def build_workflow_toolbox(
    *,
    pool: AsyncConnectionPool,
    case_id: int,
    run_id: int,
    search_service: OfficialSearchService,
    fetcher: ControlledFetcher,
) -> CopilotToolbox:
    """Dựng `CopilotToolbox` thật với `DbDraftPolicy` đọc lại hồ sơ/bằng chứng DB."""
    return CopilotToolbox(
        case_id=int(case_id),
        run_id=int(run_id),
        pool=pool,
        search_service=search_service,
        fetcher=fetcher,
        policy=DbDraftPolicy(pool),
    )


class WorkflowEngineRunner:
    """`CopilotEngineRunner` thật cho `engine_mode="workflow"`."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        settings: Settings,
        pipeline_config: PipelineConfig,
        clock: Clock,
        llm: ToolLLMClient | None = None,
        search_service: OfficialSearchService | None = None,
        fetcher: ControlledFetcher | None = None,
        http_client: httpx.AsyncClient | None = None,
        evidence_dir: Path | str | None = None,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._pipeline = pipeline_config
        self._clock = clock
        self._llm = llm
        self._search_service = search_service
        self._fetcher = fetcher
        self._http_client = http_client
        self._evidence_dir = Path(evidence_dir) if evidence_dir is not None else None

    async def _effective_settings(self, *, need_llm: bool) -> Settings:
        if not need_llm:
            return self._settings
        try:
            return await resolve_effective_settings(self._pool, self._settings)
        except Exception:
            return self._settings

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        if context.engine_mode != "workflow":
            return CopilotEngineResult(
                status="error",
                state=context.state,
                error_message="Runner Workflow chỉ nhận engine_mode='workflow'",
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
                    TavilySearchAdapter(
                        client, effective.tavily_api_key.get_secret_value()  # type: ignore[arg-type]
                    ),
                    ExaSearchAdapter(
                        client, effective.exa_api_key.get_secret_value()  # type: ignore[arg-type]
                    ),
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
            privacy: WorkflowPrivacy = PrivacyGuard(PostgresPrivacyStore(self._pool))
            toolbox = build_workflow_toolbox(
                pool=self._pool,
                case_id=context.case_id,
                run_id=context.run_id,
                search_service=search_service,
                fetcher=fetcher,
            )
            routing = guard.default_provider_routing()
            engine = WorkflowEngine(
                tools=ToolboxWorkflowTools(
                    toolbox,
                    record_blocked_source=build_blocked_source_recorder(self._pool),
                ),
                llm=OpenRouterWorkflowLLM(
                    llm,
                    provider=routing,
                    model=guard.configured_model,
                ),
                budget=BudgetGuardWorkflowBudget(
                    guard,
                    model=guard.configured_model,
                    provider=routing,
                ),
                policy=evidence_policy,
                privacy=privacy,
            )
            outcome = await engine.run(context)
            return _engine_result(outcome)
        finally:
            if owned_client is not None:
                await owned_client.aclose()


def _engine_result(outcome: WorkflowEngineResult) -> CopilotEngineResult:
    return CopilotEngineResult(
        status=outcome.status,  # type: ignore[arg-type]
        state=outcome.state,
        draft=outcome.draft,
        cost_usd=outcome.cost_usd,
        cost_unknown=outcome.cost_unknown,
        step_count=outcome.step_count,
        tool_call_count=outcome.tool_call_count,
        error_message=outcome.error_message,
    )


def build_workflow_runner(
    *,
    pool: AsyncConnectionPool,
    settings: Settings,
    pipeline_config: PipelineConfig,
    clock: Clock,
    llm: ToolLLMClient | None = None,
    search_service: OfficialSearchService | None = None,
    fetcher: ControlledFetcher | None = None,
    http_client: httpx.AsyncClient | None = None,
    evidence_dir: Path | str | None = None,
) -> WorkflowEngineRunner:
    """Factory để coordinator nối vào `create_app(copilot_runners={'workflow': ...})`.

    Khi `llm`/`search_service`/`fetcher` bị bỏ trống, runner dựng phần thiếu cho riêng
    từng run (dùng `http_client` được tiêm nếu có; nếu không tạo và đóng client tạm).
    ``settings`` có thể được thay bởi bản ghi đè DB khi cần dựng `OpenRouterLLMClient`.
    """
    return WorkflowEngineRunner(
        pool=pool,
        settings=settings,
        pipeline_config=pipeline_config,
        clock=clock,
        llm=llm,
        search_service=search_service,
        fetcher=fetcher,
        http_client=http_client,
        evidence_dir=evidence_dir,
    )
