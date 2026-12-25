"""Composition `CopilotEngineRunner` cho Nhánh A (Ticket 06).

Nối các lõi thật Ticket 02/03/04/05: `EvidencePolicy.evaluate_draft`,
`PrivacyGuard`, `CopilotBudgetGuard`, `CopilotToolbox` + `DbDraftPolicy`,
`ControlledFetcher`, `OfficialSearchService` và `CopilotRunManager`. Mọi thành phần
được dựng lại cho từng run để không rò trạng thái quota/guard giữa các hồ sơ; chỉ
provider LLM và mạng (Search/Fetcher) được thay bằng fake ở ranh giới test.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path

import httpx
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.copilot import evidence_policy
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.runner_runtime import RunnerRuntime
from traffic_law_chatbot.copilot.runtime import CopilotEngineResult, CopilotRunContext
from traffic_law_chatbot.copilot.search import (
    OfficialSearchService,
)
from traffic_law_chatbot.copilot.workflow_graph import (
    BudgetGuardWorkflowBudget,
    OpenRouterWorkflowLLM,
    ToolboxWorkflowTools,
    WorkflowEngine,
    WorkflowEngineResult,
)
from traffic_law_chatbot.db.copilot_evidence import add_evidence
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


async def load_case_evidence_excerpts(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    evidence_ids: Sequence[int],
) -> dict[int, str]:
    """Đọc lại `excerpt_text` công khai, chỉ trong phạm vi hồ sơ và đúng danh sách id."""
    ids = sorted({int(item) for item in evidence_ids if isinstance(item, int) and not isinstance(item, bool)})
    if not ids:
        return {}
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            SELECT id, excerpt_text FROM copilot_evidences
            WHERE case_id = %s AND id = ANY(%s) AND excerpt_text IS NOT NULL
            """,
            (int(case_id), ids),
        )
        rows = await cur.fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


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
        self._runtime = RunnerRuntime(
            pool, settings, pipeline_config, clock, llm, search_service, fetcher, http_client, evidence_dir
        )
        self._pool = pool
        self._pipeline = pipeline_config

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        if context.engine_mode != "workflow":
            return CopilotEngineResult(
                status="error",
                state=context.state,
                error_message="Runner Workflow chỉ nhận engine_mode='workflow'",
            )
        async with self._runtime.open(context) as (llm, guard, privacy, toolbox):
            routing = guard.default_provider_routing()

            async def load_evidence_excerpts(
                case_id: int, evidence_ids: Sequence[int]
            ) -> Mapping[int, str]:
                return await load_case_evidence_excerpts(
                    self._pool,
                    case_id=case_id,
                    evidence_ids=evidence_ids,
                )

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
                max_tokens=self._pipeline.copilot.max_tokens_workflow,
                privacy=privacy,
                load_evidence_excerpts=load_evidence_excerpts,
            )
            outcome = await engine.run(context)
            return _engine_result(outcome)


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
