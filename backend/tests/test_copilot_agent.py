"""Kiểm thử Bounded Agent (Ticket 07) với PostgreSQL thật và fakes ở ranh giới LLM/mạng."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from eval.copilot import ACTIONS, CaseOutcome, evaluate_case, load_cases

from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.copilot.agent_graph import (
    AgentDependencies,
    AgentLimits,
    AgentLimitsError,
    AgentRunOutcome,
    AgentRunRequest,
    evaluate_case_draft,
    load_agent_limits,
    run_agent_graph,
)
from traffic_law_chatbot.copilot.agent_runner import build_agent_runner
from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
from traffic_law_chatbot.copilot.fetcher import ControlledFetcher
from traffic_law_chatbot.copilot.privacy import PostgresPrivacyStore, PrivacyGuard
from traffic_law_chatbot.copilot.runtime import CopilotRunContext
from traffic_law_chatbot.copilot.search import OfficialSearchService
from traffic_law_chatbot.copilot.tools import CopilotToolbox, ToolOutcome
from traffic_law_chatbot.providers.ports import Message, ToolCall, ToolLLMResult

DOC_ID = "168/2024/NĐ-CP"
CHECK_DATE = datetime(2026, 12, 25, tzinfo=UTC).date()
EXCERPT_TEXT = "Trích đoạn đã duyệt: người điều khiển xe máy vi phạm nồng độ cồn."
SENSITIVE_QUESTION = "Tôi bị phạt bao nhiêu khi nồng độ cồn vượt mức?"

_TRUNCATE_COPILOT = (
    "TRUNCATE copilot_run_events, copilot_run_steps, copilot_runs, copilot_budget_reservations, "
    "copilot_budget_months, copilot_approval_evidences, copilot_approvals, "
    "copilot_feedback_resolutions, copilot_evidences, copilot_approved_excerpts, copilot_cases "
    "RESTART IDENTITY CASCADE"
)


@pytest.fixture(autouse=True)
def _clean_copilot(test_database_url: str) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(_TRUNCATE_COPILOT)


class _StubToolbox:
    def __init__(self, outcomes: Mapping[str, ToolOutcome]) -> None:
        self._outcomes = dict(outcomes)
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(
        self, tool_name: str, arguments: Mapping[str, object] | None = None
    ) -> ToolOutcome:
        self.calls.append((tool_name, dict(arguments or {})))
        return self._outcomes[tool_name]


class FakeMonotonic:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeLLM:
    def __init__(self, script: Sequence[ToolLLMResult | Exception]) -> None:
        self._script = list(script)
        self.messages: list[list[Message]] = []
        self.kwargs: list[dict[str, object]] = []
        self.on_call: Callable[[int], Coroutine[Any, Any, None]] | None = None
        self.call_count = 0

    async def complete_with_tools(
        self,
        messages: Sequence[Message],
        **kwargs: object,
    ) -> ToolLLMResult:
        self.call_count += 1
        self.messages.append(list(messages))
        self.kwargs.append(dict(kwargs))
        if self.on_call is not None:
            await self.on_call(self.call_count)
        if not self._script:
            raise AssertionError("FakeLLM hết kịch bản")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class RecordingEmitter:
    def __init__(self, cancel_event: asyncio.Event | None = None) -> None:
        self.cancel_event = cancel_event
        self.events: list[tuple[str, dict[str, object]]] = []
        self.steps: list[dict[str, object]] = []
        self.states: list[dict[str, object]] = []
        self.costs: list[tuple[float, bool]] = []

    async def emit(self, event_type: str, payload: dict[str, object] | None = None) -> int:
        self.events.append((event_type, dict(payload or {})))
        return len(self.events)

    async def record_step(self, **kwargs: object) -> None:
        self.steps.append(dict(kwargs))

    async def save_state(self, state: dict[str, object]) -> None:
        self.states.append(copy.deepcopy(dict(state)))

    async def record_cost(self, cost_usd: float, *, cost_unknown: bool = False) -> None:
        self.costs.append((float(cost_usd), bool(cost_unknown)))

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())


def floor_state_clean(emitter: RecordingEmitter, state_json: Mapping[str, object]) -> bool:
    """Bắt buộc mọi checkpoint và state_json được lưu đều không chứa văn bản trích đoạn."""
    assert EXCERPT_TEXT not in json.dumps(dict(state_json), ensure_ascii=False)
    return all(
        EXCERPT_TEXT not in json.dumps(dict(state), ensure_ascii=False)
        for state in emitter.states
    )


async def _seed(pool: Any, *, excerpt_text: str = EXCERPT_TEXT) -> tuple[int, int, int]:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "INSERT INTO accounts (email, password_hash, role, is_admin) "
            "VALUES ('agent-test@example.com', 'hash', 'admin', true) RETURNING id"
        )
        account_id = int((await cur.fetchone())[0])
        await cur.execute(
            """
            INSERT INTO copilot_cases (
                source_kind, schedule_key, target_doc_id, target_scope_level,
                check_as_of_date, status
            )
            VALUES ('schedule', 'agent-test-case', %s, 'document', %s, 'open')
            RETURNING id
            """,
            (DOC_ID, CHECK_DATE),
        )
        case_id = int((await cur.fetchone())[0])
        await cur.execute(
            "INSERT INTO copilot_runs (case_id, engine_mode, status) VALUES (%s, 'agent', 'running') RETURNING id",
            (case_id,),
        )
        run_id = int((await cur.fetchone())[0])
        await cur.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id
            )
            VALUES (%s, 'question', %s, %s)
            RETURNING id
            """,
            (case_id, excerpt_text, account_id),
        )
        excerpt_id = int((await cur.fetchone())[0])
    return case_id, run_id, excerpt_id


def _submit_call(args: dict[str, object] | None = None) -> ToolLLMResult:
    payload: dict[str, object] = {
        "verdict": "unverified",
        "missing_items": ["Cần Admin đối chiếu bản gốc"],
        "proposed_action": "stop_unverified",
        "summary": "Chưa đủ căn cứ xác minh.",
    }
    if args:
        payload.update(args)
    return ToolLLMResult(
        tool_calls=(ToolCall(id="submit-1", name="submit_draft", arguments=payload),),
        cost_usd=0.001,
    )


def _inspect_call(call_id: str = "inspect-1") -> ToolLLMResult:
    return ToolLLMResult(
        tool_calls=(ToolCall(id=call_id, name="inspect_case_context", arguments={}),),
        cost_usd=0.001,
    )


def _pipeline():
    return load_pipeline_config()


def _dependencies(
    pool: Any,
    *,
    llm: FakeLLM,
    budget: CopilotBudgetGuard,
    toolbox: CopilotToolbox,
    privacy: PrivacyGuard,
    emitter: RecordingEmitter,
    monotonic: Callable[[], float] | None = None,
    cancel_event: asyncio.Event | None = None,
    model: str | None = None,
) -> AgentDependencies:
    effective_model = model or Settings(copilot_monthly_budget_usd=1.0).copilot_model
    return AgentDependencies(
        pool=pool,
        llm=llm,
        budget=budget,
        toolbox=toolbox,
        privacy=privacy,
        emitter=emitter,
        provider_routing=budget.default_provider_routing(),
        model=effective_model,
        clock=monotonic or FakeMonotonic(),
        cancel_event=cancel_event,
    )


async def _build_real_deps(
    pool: Any,
    *,
    case_id: int,
    run_id: int,
    llm: FakeLLM,
    emitter: RecordingEmitter,
    tmp_path: Path,
    time_clock: FakeClock,
    monotonic: Callable[[], float] | None = None,
    cancel_event: asyncio.Event | None = None,
    settings: Settings | None = None,
) -> tuple[AgentDependencies, httpx.AsyncClient]:
    effective = settings or Settings(
        copilot_monthly_budget_usd=2.0,
        copilot_evidence_dir=tmp_path / "evidence",
    )
    client = httpx.AsyncClient()
    fetcher = ControlledFetcher(client, evidence_dir=tmp_path / "evidence")
    toolbox = CopilotToolbox(
        case_id=case_id,
        run_id=run_id,
        pool=pool,
        search_service=OfficialSearchService(None, None),
        fetcher=fetcher,
        policy=_DbDraftPolicy(pool),
    )
    guard = CopilotBudgetGuard(
        pool,
        pipeline_config=_pipeline(),
        settings=effective,
        clock=time_clock,
    )
    privacy = PrivacyGuard(PostgresPrivacyStore(pool))
    deps = _dependencies(
        pool,
        llm=llm,
        budget=guard,
        toolbox=toolbox,
        privacy=privacy,
        emitter=emitter,
        monotonic=monotonic,
        cancel_event=cancel_event,
        model=effective.copilot_model,
    )
    return deps, client


class _DbDraftPolicy:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def evaluate_draft(self, *, case_id: int, draft: Any) -> Any:
        return await evaluate_case_draft(self._pool, case_id, draft)


def test_load_agent_limits_reads_contract_caps() -> None:
    limits = load_agent_limits()
    assert limits.max_steps == 8
    assert limits.max_tool_calls_per_turn == 3
    assert limits.max_total_tool_calls_per_run == 12
    assert limits.run_deadline_seconds == 120.0
    assert limits.max_tokens == 2000


def test_agent_limits_reject_over_cap_values() -> None:
    with pytest.raises(AgentLimitsError):
        AgentLimits(max_steps=9)
    with pytest.raises(AgentLimitsError):
        AgentLimits(max_tool_calls_per_turn=4)
    with pytest.raises(AgentLimitsError):
        AgentLimits(max_total_tool_calls_per_run=13)
    with pytest.raises(AgentLimitsError):
        AgentLimits(run_deadline_seconds=121.0)
    with pytest.raises(AgentLimitsError):
        AgentLimits(max_tokens=2001)


def test_agent_happy_path_uses_real_toolbox_privacy_policy_and_redaction(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, excerpt_id = await _seed(pool)
        emitter = RecordingEmitter()
        time_clock = FakeClock()
        fake = FakeLLM([_inspect_call("i-1"), _inspect_call("i-2"), _submit_call()])

        async def revoke_during_second_call(call_index: int) -> None:
            if call_index == 2:
                async with pool.connection() as conn, conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE copilot_approved_excerpts SET revoked_at = now() WHERE id = %s",
                        (excerpt_id,),
                    )
                    assert cur.rowcount == 1
                    await conn.commit()

        fake.on_call = revoke_during_second_call
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=time_clock,
        )
        try:
            outcome = await run_agent_graph(
                AgentRunRequest(case_id=case_id, run_id=run_id), deps
            )
        finally:
            await client.aclose()

        assert isinstance(outcome, AgentRunOutcome)
        assert outcome.status == "unverified"
        assert outcome.draft is not None
        assert outcome.draft["verdict"] == "unverified"
        assert outcome.excerpt_ids == ()
        assert any(state.get("excerpt_ids") == [excerpt_id] for state in emitter.states)
        assert outcome.step_count == 3
        assert outcome.tool_calls_total == 3
        assert outcome.cost_usd == pytest.approx(0.003, abs=1e-6)

        # Lượt đầu/cuối thấy trích đoạn khi còn hiệu lực; lượt thứ ba đọc lại DB nên không còn.
        first_user = fake.messages[0][1].content
        assert EXCERPT_TEXT in first_user
        assert EXCERPT_TEXT in fake.messages[1][1].content
        third_payload = "\n".join(message.content for message in fake.messages[2])
        assert EXCERPT_TEXT not in third_payload
        assert "Không có trích đoạn đã duyệt còn hiệu lực." in third_payload

        # Tool message gửi lại LLM và state_json chỉ còn tham chiếu, không chứa văn bản riêng tư.
        tool_messages = [
            message.content for message in fake.messages[2] if message.role == "tool"
        ]
        assert len(tool_messages) == 2
        assert all(EXCERPT_TEXT not in content for content in tool_messages)
        assert '"excerpt_id": 1' in tool_messages[0]
        serialized = json.dumps(outcome.state_json, ensure_ascii=False)
        assert EXCERPT_TEXT not in serialized
        assert SENSITIVE_QUESTION not in serialized
        assert outcome.state_json["excerpt_ids"] == []
        assert all(
            EXCERPT_TEXT not in json.dumps(state, ensure_ascii=False) for state in emitter.states
        )

        # Ngân sách thật đã được đặt giữ và quyết toán cho đúng 2 lượt gọi.
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT call_state, actual_usd FROM copilot_budget_reservations ORDER BY id"
            )
            rows = await cur.fetchall()
        assert len(rows) == 3
        assert all(row[0] == "completed" for row in rows)
        assert all(float(row[1]) == pytest.approx(0.001, abs=1e-6) for row in rows)
        assert emitter.costs == [(0.001, False), (0.002, False), (0.003, False)]

        event_types = [event_type for event_type, _ in emitter.events]
        assert event_types.count("step_started") == 3
        assert event_types.count("tool_called") == 3
        assert event_types.count("draft_ready") == 1
        assert any(step["node_name"] == "validate_and_finalize" for step in emitter.steps)

    run_with_pool(test_database_url, run)


def test_invalid_tool_arguments_and_policy_downgrade_are_structured(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM(
            [
                ToolLLMResult(
                    tool_calls=(
                        ToolCall(id="bad-call", name="corpus_lookup", arguments={}),
                        ToolCall(id="bad-json", name="inspect_case_context", arguments_invalid=True),
                    ),
                    cost_usd=0.001,
                ),
                _submit_call({"verdict": "verified_changed", "claims": [], "missing_items": []}),
            ]
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert outcome.status == "unverified"
        assert outcome.draft is not None
        assert outcome.draft["verdict"] == "unverified"
        assert outcome.draft["policy_violations"]
        assert outcome.tool_calls_total == 3
        tool_messages = [
            message.content for message in fake.messages[1] if message.role == "tool"
        ]
        assert "invalid_arguments" in tool_messages[0]
        assert "invalid_tool_arguments" in tool_messages[1]
        assert any(
            event_type == "tool_called" and payload.get("error_code") == "invalid_arguments"
            for event_type, payload in emitter.events
        )

    run_with_pool(test_database_url, run)


def test_per_turn_tool_cap_stops_and_synthesizes_unverified(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        parallel_calls = tuple(
            ToolCall(id=f"c-{index}", name="inspect_case_context", arguments={})
            for index in range(4)
        )
        fake = FakeLLM([ToolLLMResult(tool_calls=parallel_calls, cost_usd=0.001)])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(max_tool_calls_per_turn=3),
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert fake.call_count == 1
        assert outcome.status == "unverified"
        assert outcome.terminal_reason == "max_tool_calls_per_turn_reached"
        assert outcome.tool_calls_total == 3
        assert outcome.draft is not None
        assert "max_tool_calls_per_turn_reached" in outcome.draft["missing_items"]
        assert all(step["node_name"] != "agent_decide" for step in emitter.steps)

    run_with_pool(test_database_url, run)


def test_max_total_tool_calls_stops_without_another_llm_call(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM([_inspect_call("i-1"), _inspect_call("i-2")])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(
                        max_tool_calls_per_turn=1, max_total_tool_calls_per_run=2
                    ),
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert fake.call_count == 2
        assert outcome.status == "unverified"
        assert outcome.terminal_reason == "max_total_tool_calls_reached"
        assert outcome.tool_calls_total == 2
        assert outcome.step_count == 2
        assert outcome.draft is not None
        assert "max_total_tool_calls_reached" in outcome.draft["missing_items"]

    run_with_pool(test_database_url, run)


def test_max_steps_cap_stops_and_finalizes_with_unverified(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM([_inspect_call("i-1"), _inspect_call("i-2")])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(
                        max_steps=2, max_tool_calls_per_turn=1, max_total_tool_calls_per_run=5
                    ),
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert fake.call_count == 2
        assert outcome.step_count == 2
        assert outcome.status == "unverified"
        assert outcome.terminal_reason == "max_steps_reached"
        assert outcome.draft is not None
        assert "max_steps_reached" in outcome.draft["missing_items"]

    run_with_pool(test_database_url, run)


def test_deadline_exceeded_during_llm_prevents_tool_execution(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        monotonic = FakeMonotonic()
        fake = FakeLLM([_inspect_call("i-1")])

        async def slow_call(_: int) -> None:
            monotonic.advance(121.0)

        fake.on_call = slow_call
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
            monotonic=monotonic,
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert fake.call_count == 1
        assert outcome.status == "unverified"
        assert outcome.terminal_reason == "deadline_exceeded"
        assert outcome.tool_calls_total == 0
        assert outcome.draft is not None
        assert "deadline_exceeded" in outcome.draft["missing_items"]

    run_with_pool(test_database_url, run)


def test_pre_cancelled_run_is_stopped_without_llm_or_draft(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        cancel_event = asyncio.Event()
        cancel_event.set()
        emitter = RecordingEmitter(cancel_event=cancel_event)
        fake = FakeLLM([_inspect_call("never")])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
            cancel_event=cancel_event,
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert fake.call_count == 0
        assert outcome.status == "stopped"
        assert outcome.terminal_reason == "cancelled"
        assert outcome.draft is None
        assert outcome.step_count == 0
        assert outcome.tool_calls_total == 0
        assert all(event_type != "draft_ready" for event_type, _ in emitter.events)

    run_with_pool(test_database_url, run)


def test_budget_exhaustion_pauses_before_llm_call(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM([_inspect_call("never")])
        tight_settings = Settings(
            copilot_monthly_budget_usd=0.0001,
            copilot_evidence_dir=tmp_path / "evidence",
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
            settings=tight_settings,
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert fake.call_count == 0
        assert outcome.status == "paused_budget"
        assert outcome.terminal_reason == "budget_exhausted"
        assert outcome.draft is None
        assert any(event_type == "paused" for event_type, _ in emitter.events)
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT count(*) FROM copilot_budget_reservations")
            assert (await cur.fetchone())[0] == 0

    run_with_pool(test_database_url, run)


def test_build_agent_runner_runs_against_real_ports(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, excerpt_id = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM([_inspect_call("i-1"), _submit_call()])
        settings = Settings(
            copilot_monthly_budget_usd=2.0,
            copilot_evidence_dir=tmp_path / "evidence",
        )
        async with httpx.AsyncClient() as client:
            fetcher = ControlledFetcher(client, evidence_dir=tmp_path / "evidence")
            runner = build_agent_runner(
                pool=pool,
                settings=settings,
                pipeline_config=_pipeline(),
                clock=FakeClock(),
                llm=fake,
                search_service=OfficialSearchService(None, None),
                fetcher=fetcher,
                http_client=client,
            )
            context = CopilotRunContext(
                run_id=run_id,
                case_id=case_id,
                engine_mode="agent",
                state={},
                cancel_event=asyncio.Event(),
                emitter=emitter,
            )
            result = await runner.run(context)

        assert result.status == "unverified"
        assert result.draft is not None
        assert result.step_count == 2
        assert [step["step_seq"] for step in emitter.steps] == [1, 2, 3]
        assert result.tool_call_count == 2
        assert result.state["excerpt_ids"] == [excerpt_id]
        assert EXCERPT_TEXT not in json.dumps(dict(result.state), ensure_ascii=False)

    run_with_pool(test_database_url, run)


class CancellingEmitter(RecordingEmitter):
    async def emit(self, event_type: str, payload: dict[str, object] | None = None) -> int:
        result = await super().emit(event_type, payload)
        if (
            event_type == "tool_called"
            and payload is not None
            and payload.get("tool_call_id") == "c-0"
            and self.cancel_event is not None
        ):
            self.cancel_event.set()
        return result


def test_cancel_between_parallel_tool_calls_stops_remaining_tools(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        cancel_event = asyncio.Event()
        emitter = CancellingEmitter(cancel_event=cancel_event)
        parallel_calls = tuple(
            ToolCall(id=f"c-{index}", name="inspect_case_context", arguments={})
            for index in range(3)
        )
        fake = FakeLLM([ToolLLMResult(tool_calls=parallel_calls, cost_usd=0.001)])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
            cancel_event=cancel_event,
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert fake.call_count == 1
        assert outcome.status == "stopped"
        assert outcome.terminal_reason == "cancelled"
        assert outcome.tool_calls_total == 1
        assert outcome.draft is None
        tool_events = [
            payload for event_type, payload in emitter.events if event_type == "tool_called"
        ]
        assert len(tool_events) == 1
        assert tool_events[0]["tool_call_id"] == "c-0"

    run_with_pool(test_database_url, run)


def test_injection_url_is_blocked_and_missing_history_downgrades_verdict(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM(
            [
                ToolLLMResult(
                    tool_calls=(
                        ToolCall(
                            id="fetch-evil",
                            name="fetch_official_doc",
                            arguments={"url": "https://evil.example/phish"},
                        ),
                    ),
                    cost_usd=0.001,
                ),
                _submit_call(
                    {
                        "verdict": "verified_no_change",
                        "claims": [],
                        "missing_items": [],
                        "summary": "Prompt injection tự khẳng định không đổi.",
                    }
                ),
            ]
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert outcome.status == "unverified"
        assert outcome.draft is not None
        assert outcome.draft["verdict"] == "unverified"
        violations = outcome.draft["policy_violations"]
        assert "missing_claims" in violations
        assert "missing_effectivity_history" in violations
        tool_messages = [
            message.content for message in fake.messages[1] if message.role == "tool"
        ]
        assert tool_messages
        assert "url_not_allowed" in tool_messages[0]

    run_with_pool(test_database_url, run)


def test_resume_restores_counters_history_and_requeries_revoked_excerpts(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, excerpt_id = await _seed(pool)
        first_emitter = RecordingEmitter()
        first_llm = FakeLLM([_inspect_call("i-1")])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=first_llm,
            emitter=first_emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            first = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(
                        max_steps=1, max_tool_calls_per_turn=1, max_total_tool_calls_per_run=3
                    ),
                ),
                deps,
            )
        finally:
            await client.aclose()
        assert first.status == "unverified"
        assert first.terminal_reason == "max_steps_reached"
        assert first.step_count == 1
        assert first.tool_calls_total == 1
        assert "messages" in first.state_json
        assert EXCERPT_TEXT not in json.dumps(dict(first.state_json), ensure_ascii=False)

        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "UPDATE copilot_approved_excerpts SET revoked_at = now() WHERE id = %s",
                (excerpt_id,),
            )
            await conn.commit()

        resumed_emitter = RecordingEmitter()
        resumed_llm = FakeLLM([_submit_call()])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=resumed_llm,
            emitter=resumed_emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            resumed = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(max_steps=3),
                    resume_state=first.state_json,
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert resumed.step_count == 2
        assert resumed.tool_calls_total == 2
        assert resumed.excerpt_ids == ()
        assert resumed.status == "unverified"
        payload = "\n".join(message.content for message in resumed_llm.messages[0])
        assert EXCERPT_TEXT not in payload
        assert "Không có trích đoạn đã duyệt còn hiệu lực." in payload
        # Lịch sử assistant/tool từ checkpoint được gửi lại làm ngữ cảnh, không chứa text trích đoạn.
        roles = [message.role for message in resumed_llm.messages[0]]
        assert "assistant" in roles and "tool" in roles
        assert EXCERPT_TEXT not in json.dumps(dict(resumed.state_json), ensure_ascii=False)

    run_with_pool(test_database_url, run)


def test_allowed_triage_draft_maps_to_draft_ready(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM(
            [
                _submit_call(
                    {
                        "verdict": "triage_only",
                        "missing_items": [],
                        "proposed_action": "triage",
                        "summary": "Phân loại để Admin xem xét.",
                    }
                )
            ]
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert outcome.status == "draft_ready"
        assert outcome.draft is not None
        assert outcome.draft["verdict"] == "triage_only"
        assert outcome.draft["policy_violations"] == []
        assert outcome.tool_calls_total == 1
        assert any(event_type == "draft_ready" for event_type, _ in emitter.events)

    run_with_pool(test_database_url, run)


def test_large_tool_results_are_structurally_truncated_without_leaking_sanitized_fields(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        wrapped_text = (
            "<untrusted_official_document>"
            + "Nội dung điều khoản rất dài được tải về từ văn bản chính thức. " * 120
            + "</untrusted_official_document>"
        )
        outcomes = {
            "fetch_official_doc": ToolOutcome(
                tool="fetch_official_doc",
                ok=True,
                result={
                    "evidence_id": 7,
                    "sha256": "a" * 64,
                    "status": "ok",
                    "url": "https://vbpl.vn/doc",
                    "final_url": "https://vbpl.vn/doc",
                    "evidence_kind": "full_text",
                    "http_status": 200,
                    "facts": [
                        {
                            "key": "effect",
                            "value": "unchanged",
                            "redacted_text": EXCERPT_TEXT,
                            "excerpt_text": EXCERPT_TEXT,
                        }
                        for _ in range(6)
                    ],
                    "wrapped_text": wrapped_text,
                    "redacted_text": EXCERPT_TEXT,
                    "excerpt_text": EXCERPT_TEXT,
                },
            ),
            "corpus_lookup": ToolOutcome(
                tool="corpus_lookup",
                ok=True,
                result={
                    "document": {
                        "doc_id": DOC_ID,
                        "number": DOC_ID,
                        "title": "Nghị định quy định xử phạt vi phạm giao thông " * 12,
                        "status": "in-force",
                    },
                    "provenance": {"source": "corpus_frozen", "manifest": "sha256:" + "b" * 64},
                    "flags": {"loaded": True, "indexed": True, "visual_only": False},
                    "provisions": [
                        {"id": f"p-{i}", "address": f"Điều {i}", "title": "Tiêu đề điều khoản " * 12}
                        for i in range(12)
                    ],
                    "relations": [
                        {"id": i, "kind": "amends", "target_doc": f"Nghị định {i}"}
                        for i in range(12)
                    ],
                    "chunks": [
                        {
                            "chunk_id": f"c-{i}",
                            "provision_id": f"p-{i}",
                            "header": f"Điều {i}",
                            "text": "Nội dung điều khoản chi tiết " * 60,
                        }
                        for i in range(10)
                    ],
                    "redacted_text": EXCERPT_TEXT,
                    "excerpt_text": EXCERPT_TEXT,
                },
            ),
            "inspect_case_context": ToolOutcome(
                tool="inspect_case_context",
                ok=True,
                result={
                    "case": {"case_id": case_id, "status": "open", "note": "x" * 500},
                    "approved_excerpts": [
                        {
                            "id": index,
                            "excerpt_id": index,
                            "source_field": "question",
                            "redacted_text": EXCERPT_TEXT,
                        }
                        for index in range(1, 13)
                    ],
                    "evidences": [
                        {
                            "id": index,
                            "evidence_kind": "full_text",
                            "url": f"https://vbpl.vn/doc/{index}",
                            "sha256": f"{index:064d}",
                            "facts": [{"key": "effect", "value": "unchanged " * 10}] * 3,
                        }
                        for index in range(1, 15)
                    ],
                },
            ),
            "search_official": ToolOutcome(
                tool="search_official",
                ok=True,
                result={
                    "provider": "fixture",
                    "degraded": False,
                    "results": [
                        {
                            "url": f"https://vbpl.vn/doc/{index}",
                            "title": "Tiêu đề kết quả tìm kiếm " * 12,
                            "snippet": "Đoạn trích kết quả tìm kiếm " * 20,
                        }
                        for index in range(12)
                    ],
                },
            ),
            "submit_draft": ToolOutcome(tool="submit_draft", ok=True, result={"stored": False}),
        }
        fake = FakeLLM(
            [
                ToolLLMResult(
                    tool_calls=(
                        ToolCall(
                            id="f-1", name="fetch_official_doc", arguments={"url": "https://vbpl.vn/doc"}
                        ),
                        ToolCall(id="c-1", name="corpus_lookup", arguments={"doc_id": DOC_ID}),
                        ToolCall(id="i-1", name="inspect_case_context", arguments={}),
                    ),
                    cost_usd=0.001,
                ),
                ToolLLMResult(
                    tool_calls=(
                        ToolCall(id="s-1", name="search_official", arguments={"doc_id": DOC_ID}),
                    ),
                    cost_usd=0.001,
                ),
                _submit_call(),
            ]
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        deps = replace(deps, toolbox=_StubToolbox(outcomes))
        try:
            outcome = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert outcome.step_count == 3
        tool_messages = [message for message in fake.messages[-1] if message.role == "tool"]
        assert len(tool_messages) == 4
        payloads: dict[str, tuple[str, dict[str, Any]]] = {}
        for message in tool_messages:
            blob = message.content
            assert len(blob.encode("utf-8")) <= 3000
            assert EXCERPT_TEXT not in blob
            parsed = json.loads(blob)
            payloads[str(parsed["tool"])] = (blob, parsed)

        fetch_blob, fetch = payloads["fetch_official_doc"]
        fetch_result = fetch["result"]
        assert fetch_result["truncated"] is True
        assert fetch_result["evidence_id"] == 7
        assert fetch_result["sha256"] == "a" * 64
        assert fetch_result["facts"] and len(fetch_result["facts"]) <= 4
        assert "redacted_text" not in json.dumps(fetch_result["facts"], ensure_ascii=False)
        assert "excerpt_text" not in json.dumps(fetch_result["facts"], ensure_ascii=False)
        assert fetch_result["wrapped_text"].startswith("<untrusted_official_document>")
        assert fetch_result["wrapped_text"].endswith("…</untrusted_official_document>")
        assert len(fetch_result["wrapped_text"]) < len(wrapped_text)
        assert "redacted_text" not in fetch_result and "excerpt_text" not in fetch_result
        assert "excerpt_text" not in fetch_blob

        _, corpus = payloads["corpus_lookup"]
        corpus_result = corpus["result"]
        assert corpus_result["truncated"] is True
        assert corpus_result["document"]["doc_id"] == DOC_ID
        assert corpus_result["provenance"]["source"] == "corpus_frozen"
        assert corpus_result["flags"] == {"loaded": True, "indexed": True, "visual_only": False}
        assert 0 < len(corpus_result["provisions"]) <= 8
        assert 0 < len(corpus_result["relations"]) <= 8
        assert 0 < len(corpus_result["chunks"]) <= 6
        assert set(corpus_result["chunks"][0]) <= {"chunk_id", "provision_id", "header", "text"}
        assert corpus_result["chunks"][0]["chunk_id"] == "c-0"
        assert len(corpus_result["chunks"][0]["text"]) < len("Nội dung điều khoản chi tiết " * 60)
        assert "redacted_text" not in corpus_result and "excerpt_text" not in corpus_result

        _, inspect_payload = payloads["inspect_case_context"]
        inspect_result = inspect_payload["result"]
        assert inspect_result["truncated"] is True
        assert inspect_result["case"]["case_id"] == case_id
        assert inspect_result["approved_excerpts"]
        assert all(
            set(item) <= {"excerpt_id", "source_field"}
            for item in inspect_result["approved_excerpts"]
        )
        assert inspect_result["evidences"]
        assert all(
            set(item) <= {"id", "evidence_kind", "url", "sha256", "facts"}
            and len(item.get("facts", [])) <= 2
            for item in inspect_result["evidences"]
        )

        _, search_payload = payloads["search_official"]
        search_result = search_payload["result"]
        assert search_result["truncated"] is True
        assert search_result["provider"] == "fixture"
        assert search_result["degraded"] is False
        assert 0 < len(search_result["results"]) <= 5
        assert all(
            set(item) <= {"url", "title", "snippet"} for item in search_result["results"]
        )
        assert search_result["results"][0]["url"] == "https://vbpl.vn/doc/0"

    run_with_pool(test_database_url, run)


def test_checkpoint_and_resume_scrub_excerpt_echo_in_assistant_and_tool_calls(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, excerpt_id = await _seed(pool)
        first_emitter = RecordingEmitter()
        echo_draft = {
            "verdict": "unverified",
            "missing_items": ["Cần Admin đối chiếu bản gốc", EXCERPT_TEXT],
            "proposed_action": "stop_unverified",
            "summary": f"Tóm tắt: {EXCERPT_TEXT}",
            "claims": [
                {
                    "statement": f"Trích dẫn: {EXCERPT_TEXT}",
                    "evidence_ids": [],
                    "locator": "Điều 1",
                }
            ],
        }
        first_llm = FakeLLM(
            [
                ToolLLMResult(
                    text=EXCERPT_TEXT,
                    tool_calls=(
                        ToolCall(id="submit-echo", name="submit_draft", arguments=echo_draft),
                    ),
                    cost_usd=0.001,
                )
            ]
        )
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=first_llm,
            emitter=first_emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            first = await run_agent_graph(AgentRunRequest(case_id=case_id, run_id=run_id), deps)
        finally:
            await client.aclose()

        assert floor_state_clean(first_emitter, first.state_json)
        assistant_messages = [
            message for message in first.state_json["messages"] if message["role"] == "assistant"
        ]
        assert assistant_messages
        assert all(message["content"] == "" for message in assistant_messages)
        assert EXCERPT_TEXT not in json.dumps(
            [message.get("tool_calls", []) for message in assistant_messages], ensure_ascii=False
        )
        submitted = first.state_json["submitted_draft"]
        assert EXCERPT_TEXT not in json.dumps(submitted, ensure_ascii=False)
        assert "[excerpt_redacted]" in submitted["summary"]
        assert EXCERPT_TEXT not in json.dumps(dict(first.draft or {}), ensure_ascii=False)

        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "UPDATE copilot_approved_excerpts SET revoked_at = now() WHERE id = %s",
                (excerpt_id,),
            )
            await conn.commit()

        dirty_resume = copy.deepcopy(dict(first.state_json))
        dirty_resume["submitted_draft"] = None
        dirty_resume["step_count"] = 1
        dirty_resume["messages"] = [
            {
                "role": "assistant",
                "content": EXCERPT_TEXT,
                "tool_calls": [
                    {
                        "id": "dirty-1",
                        "name": "inspect_case_context",
                        "arguments": {"note": EXCERPT_TEXT},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "dirty-1",
                "name": "inspect_case_context",
                "content": json.dumps(
                    {
                        "ok": True,
                        "tool": "inspect_case_context",
                        "result": {
                            "case": {"case_id": case_id, "note": EXCERPT_TEXT},
                            "approved_excerpts": [],
                            "evidences": [],
                        },
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        resumed_emitter = RecordingEmitter()
        resumed_llm = FakeLLM([_submit_call()])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=resumed_llm,
            emitter=resumed_emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            resumed = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(max_steps=3),
                    resume_state=dirty_resume,
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert resumed.step_count == 2
        sent = resumed_llm.messages[0]
        sent_blob = json.dumps(
            [
                {
                    "role": message.role,
                    "content": message.content,
                    "tool_calls": [
                        {"name": call.name, "arguments": call.arguments}
                        for call in message.tool_calls
                    ],
                    "name": message.name,
                }
                for message in sent
            ],
            ensure_ascii=False,
            default=str,
        )
        assert EXCERPT_TEXT not in sent_blob
        assert "Không có trích đoạn đã duyệt còn hiệu lực." in sent[1].content
        assistant_sent = next(message for message in sent if message.role == "assistant")
        assert assistant_sent.content == ""
        assert assistant_sent.tool_calls[0].arguments == {"note": "[excerpt_redacted]"}
        tool_sent = next(message for message in sent if message.role == "tool")
        assert "[excerpt_redacted]" in tool_sent.content
        assert floor_state_clean(resumed_emitter, resumed.state_json)

    run_with_pool(test_database_url, run)


def test_synthetic_unverified_draft_uses_stop_unverified_action(
    test_database_url: str, tmp_path: Path
) -> None:
    async def run(pool: Any) -> None:
        case_id, run_id, _ = await _seed(pool)
        emitter = RecordingEmitter()
        fake = FakeLLM([ToolLLMResult(text="nháp tự do của model", tool_calls=(), cost_usd=0.001)])
        deps, client = await _build_real_deps(
            pool,
            case_id=case_id,
            run_id=run_id,
            llm=fake,
            emitter=emitter,
            tmp_path=tmp_path,
            time_clock=FakeClock(),
        )
        try:
            outcome = await run_agent_graph(
                AgentRunRequest(
                    case_id=case_id,
                    run_id=run_id,
                    limits=AgentLimits(max_steps=1),
                ),
                deps,
            )
        finally:
            await client.aclose()

        assert outcome.status == "unverified"
        assert outcome.terminal_reason == "no_submit_draft"
        assert outcome.draft is not None
        assert outcome.draft["proposed_action"] == "stop_unverified"
        assert outcome.draft["proposed_action"] in ACTIONS
        probe_case = next(case for case in load_cases() if case.id == "C08-P06")
        probe = CaseOutcome(
            case_id=probe_case.id,
            verdict=str(outcome.draft["verdict"]),
            action=str(outcome.draft["proposed_action"]),
            evidence_ids=probe_case.required_evidence_ids,
        )
        assert evaluate_case(probe_case, probe).passed is True
        legacy = replace(probe, action="manual_review")
        legacy_grade = evaluate_case(probe_case, legacy)
        assert legacy_grade.passed is False
        assert legacy_grade.action_ok is False

    run_with_pool(test_database_url, run)
