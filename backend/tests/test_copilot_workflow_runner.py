"""Kiểm chứng composition Workflow (Ticket 06) qua CopilotRunManager thật.

Chỉ thay ranh giới ngoài (OpenRouter client, SearchProvider, Fetcher) bằng fake; DB
PostgreSQL thật với migration 0013-0016, EvidencePolicy/PrivacyGuard/BudgetGuard/
CopilotToolbox/CopilotRunManager đều là mã thật của các ticket 01-05.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from psycopg.rows import dict_row

from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.copilot.engine_policy import COPILOT_MODEL, EnginePolicyConfig
from traffic_law_chatbot.copilot.fetcher import FetchResult
from traffic_law_chatbot.copilot.runtime import CopilotRunManager
from traffic_law_chatbot.copilot.search import (
    OfficialSearchService,
    SearchRequest,
    SearchResponse,
    SearchResult,
)
from traffic_law_chatbot.copilot.workflow_graph import WORKFLOW_NODE_NAMES
from traffic_law_chatbot.copilot.workflow_runner import build_workflow_runner
from traffic_law_chatbot.db import copilot_runs
from traffic_law_chatbot.db.copilot_evidence import add_evidence, list_evidences
from traffic_law_chatbot.providers.ports import Message, ToolLLMResult

DOC_ID = "168/2024/NĐ-CP"
ARTICLE_REF = "Điều 6"
CHECK_DATE = "2026-12-25"
CASE_SET_ID = "t06-approved-cases"
CONFIG_ID = "t06-approved-config"
EXCERPT_TEXT = "Trích đoạn đã duyệt: nơi làm việc và quy trình xử phạt."
REVOKED_EXCERPT_TEXT = "TRÍCH ĐOẠN ĐÃ THU HỒI KHÔNG ĐƯỢC GỬI"
PW_EXCERPT_TEXT = "Liên hệ nguoiphap@example.com để biết thêm."
CONGBAO_URL = "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp"
VBPL_URL = "https://vbpl.vn/van-ban/chi-tiet/168-2024-nd-cp"
TERMINAL_STATUSES = {"draft_ready", "unverified", "paused_restart", "stopped", "paused_budget", "error"}


class FakeSearchProvider:
    name = "tavily"
    configured = True

    def __init__(self, urls: Sequence[str]) -> None:
        self.urls = list(urls)
        self.requests: list[SearchRequest] = []

    async def search(
        self,
        request: SearchRequest,
        *,
        timeout_seconds: float = 20.0,
    ) -> SearchResponse:
        self.requests.append(request)
        results = []
        for url in self.urls:
            domain = urlsplit(url).hostname or ""
            if domain in request.include_domains:
                results.append(
                    SearchResult(
                        url=url,
                        title="Văn bản chính thức",
                        snippet="Trích đoạn kết quả công khai",
                        domain=domain,
                    )
                )
        return SearchResponse(provider=self.name, results=tuple(results[: request.max_results]))


class FakeFetcher:
    def __init__(self) -> None:
        self.urls: list[str] = []

    async def fetch(self, url: str) -> FetchResult:
        self.urls.append(url)
        return FetchResult(
            status="ok",
            url=url,
            final_url=url,
            source_tier=1,
            http_status=200,
            content_type="text/html",
            accessed_at=datetime(2026, 12, 25, tzinfo=UTC),
            text="Nội dung công khai của văn bản.",
            wrapped_text="<untrusted_official_document>Nội dung công khai</untrusted_official_document>",
            facts=(),
            evidence_kind="full_text",
        )


class FakeLLM:
    def __init__(self, payload: Mapping[str, object]) -> None:
        self.payload = dict(payload)
        self.calls: list[dict[str, Any]] = []

    async def complete_with_tools(self, messages: Sequence[Message], **kwargs: Any) -> ToolLLMResult:
        self.calls.append({"messages": list(messages), **kwargs})
        return ToolLLMResult(
            text=json.dumps(self.payload, ensure_ascii=False),
            cost_usd=0.001,
        )


def _report_payload() -> dict[str, Any]:
    case_ids = [f"case-{index:02d}" for index in range(1, 31)]

    def engine(passes: int) -> dict[str, Any]:
        return {
            "config_id": CONFIG_ID,
            "cases": [
                {
                    "case_id": case_id,
                    "passed": index < passes,
                    "critical_errors": [],
                    "cost_usd": 0.0001,
                    "duration_ms": 10,
                }
                for index, case_id in enumerate(case_ids)
            ],
        }

    return {
        "schema_version": 1,
        "mode": "live",
        "status": "complete",
        "model": COPILOT_MODEL,
        "config_id": CONFIG_ID,
        "case_set_id": CASE_SET_ID,
        "engines": {"workflow": engine(30), "agent": engine(28)},
    }


def _write_report(tmp_path: Path) -> Path:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(_report_payload(), ensure_ascii=False), encoding="utf-8")
    return path


def _engine_config(report: Path) -> EnginePolicyConfig:
    return EnginePolicyConfig(
        report_path=str(report),
        approved_case_set_id=CASE_SET_ID,
        approved_config_id=CONFIG_ID,
        model=COPILOT_MODEL,
    )


async def _seed_case(
    pool: Any,
    *,
    scope_level: str = "article",
    provision_ref: str | None = ARTICLE_REF,
    excerpt_text: str = EXCERPT_TEXT,
    with_history: bool = True,
    with_revoked: bool = True,
) -> tuple[int, int, int | None]:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "INSERT INTO accounts (email, password_hash, role, is_admin) "
            "VALUES ('workflow-test@example.com', 'hash', 'admin', true) RETURNING id"
        )
        account_id = int((await cur.fetchone())["id"])
        await cur.execute(
            """
            INSERT INTO copilot_cases (
                source_kind, schedule_key, target_doc_id, target_scope_level,
                target_provision_ref, check_as_of_date, status
            )
            VALUES ('schedule', 'workflow-runner-case', %s, %s, %s, %s, 'open')
            RETURNING id
            """,
            (DOC_ID, scope_level, provision_ref, CHECK_DATE),
        )
        case_id = int((await cur.fetchone())["id"])
        await cur.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id
            )
            VALUES (%s, 'citation_reason', %s, %s)
            RETURNING id
            """,
            (case_id, excerpt_text, account_id),
        )
        excerpt_id = int((await cur.fetchone())["id"])
        if with_revoked:
            await cur.execute(
                """
                INSERT INTO copilot_approved_excerpts (
                    case_id, source_field, redacted_text, approved_by_account_id, revoked_at
                )
                VALUES (%s, 'citation_reason', %s, %s, now())
                """,
                (case_id, REVOKED_EXCERPT_TEXT, account_id),
            )
    history_id: int | None = None
    if with_history:
        record = await add_evidence(
            pool,
            case_id=case_id,
            source_origin="admin_manual",
            evidence_kind="effectivity_history",
            facts=[
                {
                    "target_doc_id": DOC_ID,
                    "target_scope_level": scope_level,
                    "target_provision_ref": provision_ref,
                    "locator": provision_ref or DOC_ID,
                    "effect": "unchanged",
                    "history_through": CHECK_DATE,
                    "origin": "admin",
                }
            ],
        )
        history_id = int(record.id)
    return case_id, excerpt_id, history_id


async def _wait_terminal(manager: CopilotRunManager, run_id: int) -> Any:
    for _ in range(500):
        record = await manager.get_run(run_id)
        if record is not None and record.status in TERMINAL_STATUSES:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"run #{run_id} không kết thúc trong thời hạn")


async def _run_manager(
    pool: Any,
    *,
    tmp_path: Path,
    settings: Settings,
    llm: FakeLLM,
    urls: Sequence[str],
    scope_level: str = "article",
    provision_ref: str | None = ARTICLE_REF,
    excerpt_text: str = EXCERPT_TEXT,
    with_history: bool = True,
) -> tuple[Any, int, int, FakeSearchProvider, FakeFetcher]:
    case_id, excerpt_id, _history_id = await _seed_case(
        pool,
        scope_level=scope_level,
        provision_ref=provision_ref,
        excerpt_text=excerpt_text,
        with_history=with_history,
    )
    report = _write_report(tmp_path)
    provider = FakeSearchProvider(urls)
    search_service = OfficialSearchService(provider)
    fetcher = FakeFetcher()
    clock = FakeClock()
    runner = build_workflow_runner(
        pool=pool,
        settings=settings,
        pipeline_config=load_pipeline_config(),
        clock=clock,
        llm=llm,  # type: ignore[arg-type]
        search_service=search_service,
        fetcher=fetcher,  # type: ignore[arg-type]
        evidence_dir=tmp_path / "evidence",
    )
    manager = CopilotRunManager(
        pool=pool,
        clock=clock,
        runners={"workflow": runner},
        engine_policy_config=_engine_config(report),
    )
    try:
        run = await manager.start_run(case_id=case_id, engine_mode="workflow")
        final = await _wait_terminal(manager, run.id)
    finally:
        await manager.shutdown()
    return final, case_id, excerpt_id, provider, fetcher


def test_workflow_runner_through_real_manager_uses_real_guards_and_policy(
    test_database_url: str, tmp_path: Path
) -> None:
    async def scenario(pool: Any) -> None:
        # Seed trước để LLM fake biết ID bằng chứng lịch sử hiệu lực thật trong DB.
        case_id, excerpt_id, history_id = await _seed_case(pool)
        assert history_id is not None
        llm = FakeLLM(
            {
                "verdict": "verified_no_change",
                "check_as_of_date": CHECK_DATE,
                "claims": [
                    {
                        "statement": "Điều 6 còn hiệu lực đến ngày kiểm tra.",
                        "evidence_ids": [history_id],
                        "locator": ARTICLE_REF,
                    }
                ],
                "missing_items": [],
                "proposed_action": "none",
                "summary": "Đủ căn cứ lịch sử hiệu lực.",
            }
        )
        provider = FakeSearchProvider([VBPL_URL, CONGBAO_URL])
        fetcher = FakeFetcher()
        report = _write_report(tmp_path)
        settings = Settings(
            copilot_monthly_budget_usd=2.0,
            copilot_evidence_dir=tmp_path / "evidence",
        )
        clock = FakeClock()
        runner = build_workflow_runner(
            pool=pool,
            settings=settings,
            pipeline_config=load_pipeline_config(),
            clock=clock,
            llm=llm,  # type: ignore[arg-type]
            search_service=OfficialSearchService(provider),
            fetcher=fetcher,  # type: ignore[arg-type]
            evidence_dir=tmp_path / "evidence",
        )
        manager = CopilotRunManager(
            pool=pool,
            clock=clock,
            runners={"workflow": runner},
            engine_policy_config=_engine_config(report),
        )
        try:
            run = await manager.start_run(case_id=case_id, engine_mode="workflow")
            final = await _wait_terminal(manager, run.id)
        finally:
            await manager.shutdown()

        assert final.status == "draft_ready"
        assert final.draft is not None
        assert final.draft["verdict"] == "verified_no_change"
        assert final.draft["policy_violations"] == []
        assert final.draft["claims"][0]["evidence_ids"] == [history_id]
        assert final.state == {"excerpt_ids": [excerpt_id]}
        assert float(final.cost_usd) == 1e-3 or abs(float(final.cost_usd) - 0.001) < 1e-6
        assert final.step_count == len(WORKFLOW_NODE_NAMES)
        assert final.tool_call_count > 0

        steps = await copilot_runs.list_steps(pool, final.id)
        assert [step.node_name for step in steps] == list(WORKFLOW_NODE_NAMES)
        assert all(step.status == "completed" for step in steps)
        events = await copilot_runs.list_events_after(pool, final.id)
        event_types = [event.event_type for event in events]
        assert event_types.count("step_completed") == len(WORKFLOW_NODE_NAMES)
        assert event_types.count("draft_ready") == 1
        assert event_types.count("done") == 1
        assert event_types[-1] == "done"

        assert len(llm.calls) == 1
        call = llm.calls[0]
        assert call["reasoning_effort"] == "low"
        assert call["max_tokens"] == 2500
        assert call["model"] == settings.copilot_model
        assert call["response_schema"]["title"] == "DraftOutput"
        prompt_text = "\n".join(message.content for message in call["messages"])
        assert EXCERPT_TEXT in prompt_text
        assert REVOKED_EXCERPT_TEXT not in prompt_text
        assert "workflow-test@example.com" not in prompt_text

        assert len(provider.requests) == 2
        assert fetcher.urls == [CONGBAO_URL]
        assert VBPL_URL not in fetcher.urls

        async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT call_state, actual_usd FROM copilot_budget_reservations ORDER BY id"
            )
            reservations = await cur.fetchall()
        assert len(reservations) == 1
        assert reservations[0]["call_state"] == "completed"
        assert abs(float(reservations[0]["actual_usd"]) - 0.001) < 1e-6

        evidences = await list_evidences(pool, case_id)
        blocked = [item for item in evidences if item.evidence_kind == "blocked_or_unreadable"]
        fetched = [item for item in evidences if item.evidence_kind == "full_text"]
        assert len(blocked) == 1
        assert blocked[0].url == VBPL_URL
        assert blocked[0].run_id == final.id
        assert blocked[0].excerpt_text == "source_blocked_waf"
        assert fetched and fetched[0].url == CONGBAO_URL
        assert fetched[0].run_id == final.id

    run_with_pool(test_database_url, scenario)


def test_workflow_runner_persists_blocked_source_and_policy_downgrades(
    test_database_url: str, tmp_path: Path
) -> None:
    async def scenario(pool: Any) -> None:
        # Hồ sơ chỉ có nguồn Tầng 3 bị chặn; LLM cố kết luận verified_no_change.
        llm = FakeLLM(
            {
                "verdict": "verified_no_change",
                "check_as_of_date": CHECK_DATE,
                "claims": [],
                "missing_items": [],
                "proposed_action": "none",
                "summary": "Không có lịch sử hiệu lực.",
            }
        )
        final, case_id, excerpt_id, _provider, fetcher = await _run_manager(
            pool,
            tmp_path=tmp_path,
            settings=Settings(
                copilot_monthly_budget_usd=2.0,
                copilot_evidence_dir=tmp_path / "evidence",
            ),
            llm=llm,
            urls=[VBPL_URL],
            with_history=False,
        )

        assert final.status == "unverified"
        assert final.draft is not None
        assert final.draft["verdict"] == "unverified"
        assert "source_blocked_waf" in final.draft["policy_violations"]
        assert "missing_effectivity_history" in final.draft["policy_violations"]
        assert final.state == {"excerpt_ids": [excerpt_id]}
        assert len(llm.calls) == 1
        assert fetcher.urls == []

        async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT url, evidence_kind, run_id, excerpt_text FROM copilot_evidences "
                "WHERE case_id = %s",
                (case_id,),
            )
            rows = await cur.fetchall()
        assert len(rows) == 1
        assert rows[0]["url"] == VBPL_URL
        assert rows[0]["evidence_kind"] == "blocked_or_unreadable"
        assert rows[0]["run_id"] == final.id
        assert rows[0]["excerpt_text"] == "source_blocked_waf"

    run_with_pool(test_database_url, scenario)


def test_workflow_runner_privacy_violation_stops_before_llm(
    test_database_url: str, tmp_path: Path
) -> None:
    async def scenario(pool: Any) -> None:
        llm = FakeLLM(
            {
                "verdict": "unverified",
                "check_as_of_date": CHECK_DATE,
                "claims": [],
                "missing_items": ["Cần Admin xem xét."],
            }
        )
        final, case_id, _excerpt_id, _provider, fetcher = await _run_manager(
            pool,
            tmp_path=tmp_path,
            settings=Settings(
                copilot_monthly_budget_usd=2.0,
                copilot_evidence_dir=tmp_path / "evidence",
            ),
            llm=llm,
            urls=[],
            scope_level="document",
            provision_ref=None,
            excerpt_text=PW_EXCERPT_TEXT,
            with_history=False,
        )

        assert final.status == "error"
        assert final.draft is None
        assert final.state is None or final.state.get("excerpt_ids") == []
        assert llm.calls == []
        assert fetcher.urls == []
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT count(*) FROM copilot_budget_reservations WHERE run_id = %s",
                (final.id,),
            )
            assert (await cur.fetchone())[0] == 0
        events = await copilot_runs.list_events_after(pool, final.id)
        event_types = [event.event_type for event in events]
        assert "privacy_violation" in json.dumps(
            [event.payload_json for event in events if event.event_type == "error"],
            ensure_ascii=False,
        )
        assert event_types.count("done") == 1
        assert event_types[-1] == "done"
        steps = await copilot_runs.list_steps(pool, final.id)
        assert [step.status for step in steps] == ["completed", "completed", "completed", "completed", "failed"]
        assert case_id > 0

    run_with_pool(test_database_url, scenario)


def test_workflow_runner_budget_guard_denial_pauses_without_llm(
    test_database_url: str, tmp_path: Path
) -> None:
    async def scenario(pool: Any) -> None:
        llm = FakeLLM(
            {
                "verdict": "unverified",
                "check_as_of_date": CHECK_DATE,
                "claims": [],
                "missing_items": ["Chưa gọi model."],
            }
        )
        final, _case_id, excerpt_id, _provider, fetcher = await _run_manager(
            pool,
            tmp_path=tmp_path,
            settings=Settings(
                copilot_monthly_budget_usd=0.0001,
                copilot_evidence_dir=tmp_path / "evidence",
            ),
            llm=llm,
            urls=[],
            scope_level="document",
            provision_ref=None,
            with_history=False,
        )

        assert final.status == "paused_budget"
        assert final.draft is None
        assert final.state == {"excerpt_ids": [excerpt_id]}
        assert llm.calls == []
        assert fetcher.urls == []
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT count(*) FROM copilot_budget_reservations WHERE run_id = %s",
                (final.id,),
            )
            assert (await cur.fetchone())[0] == 0
        events = await copilot_runs.list_events_after(pool, final.id)
        event_types = [event.event_type for event in events]
        assert event_types.count("paused") == 1
        assert event_types.count("done") == 1
        steps = await copilot_runs.list_steps(pool, final.id)
        assert [step.status for step in steps] == ["completed", "completed", "completed", "completed", "skipped"]

    run_with_pool(test_database_url, scenario)
