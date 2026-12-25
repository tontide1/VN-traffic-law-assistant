"""Hợp đồng Companion Orchestrator và endpoint Companion (Ticket 10, AC11)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from traffic_law_chatbot.copilot.companion import (
    BudgetSnapshot,
    CompanionContext,
    CompanionOrchestrator,
    CompanionRunBlocked,
    CompanionRunConflict,
)
from traffic_law_chatbot.copilot.engine_policy import EnginePolicy
from traffic_law_chatbot.copilot.runtime import ActiveRunConflictError, EngineNotAllowedError
from traffic_law_chatbot.providers.ports import Message

COMPANION_PATH = "/api/admin/copilot/companion/message"
ADMIN_EMAIL = "companion-admin@example.com"
PASSWORD = "matkhau123"
WRITE_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class FakePrivacyViolation(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class FakeToolLLMResult:
    def __init__(self, text: str, *, cost_usd: float = 0.0, cost_unknown: bool = False) -> None:
        self.text = text
        self.cost_usd = cost_usd
        self.cost_unknown = cost_unknown


@dataclass(frozen=True, slots=True)
class FakeBudgetGrant:
    reservation_id: int
    amount_usd: float
    month: str = "2026-12"


class RecordingPrivacyGuard:
    def __init__(
        self,
        *,
        allow: bool = True,
        blocked_markers: tuple[str, ...] = (),
        error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.allow = allow
        self.blocked_markers = tuple(marker.casefold() for marker in blocked_markers)
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.events = events if events is not None else []

    async def assert_companion_message_allowed(
        self,
        message: str,
        *,
        case_id: int | None = None,
        trace_id: int | None = None,
        feedback_ref: tuple[str, int] | None = None,
        extra_questions: tuple[str, ...] = (),
    ) -> None:
        self.events.append("privacy")
        self.calls.append(
            {
                "message": message,
                "case_id": case_id,
                "trace_id": trace_id,
                "extra_questions": extra_questions,
            }
        )
        if self.error is not None:
            raise self.error
        lowered = message.casefold()
        if not self.allow or any(marker in lowered for marker in self.blocked_markers):
            raise FakePrivacyViolation("email_detected")


class RecordingBudgetGuard:
    def __init__(
        self,
        *,
        allow_reserve: bool = True,
        snapshot_value: BudgetSnapshot | None = None,
        amount_usd: float = 0.0123,
        reserve_error: Exception | None = None,
        dispatch_error: Exception | None = None,
        settle_error: Exception | None = None,
        snapshot_error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.allow_reserve = allow_reserve
        self.snapshot_value = snapshot_value or BudgetSnapshot(
            month="2026-12",
            spent_usd=0.5,
            reserved_usd=0.1,
            limit_usd=2.0,
            warning_usd=1.6,
            remaining_usd=1.4,
            warning_active=False,
        )
        self.amount_usd = amount_usd
        self.reserve_error = reserve_error
        self.dispatch_error = dispatch_error
        self.settle_error = settle_error
        self.snapshot_error = snapshot_error
        self.status_calls = 0
        self.reserve_calls: list[dict[str, Any]] = []
        self.dispatched_calls: list[int] = []
        self.settle_calls: list[dict[str, Any]] = []
        self.events = events if events is not None else []

    async def status(self) -> BudgetSnapshot:
        self.status_calls += 1
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return self.snapshot_value

    async def reserve_call(
        self,
        *,
        owner_kind: str,
        call_kind: str,
        model: str,
        payload: dict[str, object],
        max_tokens: int,
        provider: object | None,
        companion_turn_id: str | None = None,
    ) -> FakeBudgetGrant | None:
        self.events.append("reserve")
        self.reserve_calls.append(
            {
                "owner_kind": owner_kind,
                "call_kind": call_kind,
                "model": model,
                "payload": dict(payload),
                "max_tokens": max_tokens,
                "provider": provider,
                "companion_turn_id": companion_turn_id,
            }
        )
        if self.reserve_error is not None:
            raise self.reserve_error
        if not self.allow_reserve:
            return None
        return FakeBudgetGrant(reservation_id=len(self.reserve_calls), amount_usd=self.amount_usd)

    async def mark_dispatched(self, reservation_id: int) -> None:
        self.events.append("dispatched")
        self.dispatched_calls.append(reservation_id)
        if self.dispatch_error is not None:
            raise self.dispatch_error

    async def settle(
        self,
        reservation_id: int,
        *,
        actual_cost_usd: float | None = None,
        cost_unknown: bool = False,
        uncertain: bool = False,
    ) -> bool:
        self.events.append("settle")
        self.settle_calls.append(
            {
                "reservation_id": reservation_id,
                "actual_cost_usd": actual_cost_usd,
                "cost_unknown": cost_unknown,
                "uncertain": uncertain,
            }
        )
        if self.settle_error is not None:
            raise self.settle_error
        return True


class RecordingLLM:
    def __init__(
        self,
        *,
        text: str = "Hồ sơ còn thiếu lịch sử hiệu lực; cần bổ sung nguồn.",
        cost_usd: float = 0.0021,
        cost_unknown: bool = False,
        error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.text = text
        self.cost_usd = cost_usd
        self.cost_unknown = cost_unknown
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.events = events if events is not None else []

    async def complete_with_tools(
        self,
        messages: list[Message],
        *,
        tools: object = None,
        tool_choice: object = None,
        model: str | None = None,
        reasoning_effort: str = "low",
        max_tokens: int = 2000,
        provider: object | None = None,
        **kwargs: Any,
    ) -> FakeToolLLMResult:
        del kwargs
        self.events.append("llm")
        self.calls.append(
            {
                "messages": [{"role": message.role, "content": message.content} for message in messages],
                "tools": tools,
                "tool_choice": tool_choice,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "max_tokens": max_tokens,
                "provider": provider,
            }
        )
        if self.error is not None:
            raise self.error
        return FakeToolLLMResult(self.text, cost_usd=self.cost_usd, cost_unknown=self.cost_unknown)


class FakeRunRecord:
    def __init__(self, run_id: int, status: str, engine_mode: str) -> None:
        self.id = run_id
        self.status = status
        self.engine_mode = engine_mode


class RecordingRunManager:
    def __init__(
        self,
        *,
        result: FakeRunRecord | None = None,
        error: Exception | None = None,
    ) -> None:
        self.result = result or FakeRunRecord(run_id=5, status="running", engine_mode="workflow")
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def start_run(
        self,
        *,
        case_id: int,
        engine_mode: str | None,
    ) -> FakeRunRecord:
        self.calls.append({"case_id": case_id, "engine_mode": engine_mode})
        if self.error is not None:
            raise self.error
        return FakeRunRecord(
            run_id=self.result.id,
            status=self.result.status,
            engine_mode=engine_mode or self.result.engine_mode,
        )


def _orchestrator(
    *,
    privacy: RecordingPrivacyGuard | None = None,
    budget: RecordingBudgetGuard | None = None,
    run_manager: RecordingRunManager | None = None,
    llm: RecordingLLM | None = None,
    model: str = "deepseek/deepseek-v4.1-flash-1214",
    provider: object | None = None,
) -> tuple[CompanionOrchestrator, RecordingPrivacyGuard, RecordingBudgetGuard, RecordingRunManager, RecordingLLM]:
    privacy = privacy or RecordingPrivacyGuard()
    budget = budget or RecordingBudgetGuard()
    run_manager = run_manager or RecordingRunManager()
    llm = llm or RecordingLLM()
    return (
        CompanionOrchestrator(
            privacy=privacy,
            budget=budget,
            run_manager=run_manager,
            llm=llm,
            model=model,
            provider=provider,
        ),
        privacy,
        budget,
        run_manager,
        llm,
    )


def _empty_recorders() -> tuple[RecordingPrivacyGuard, RecordingBudgetGuard, RecordingRunManager, RecordingLLM]:
    privacy = RecordingPrivacyGuard()
    budget = RecordingBudgetGuard()
    run_manager = RecordingRunManager()
    llm = RecordingLLM()
    return privacy, budget, run_manager, llm


def asyncio_run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.mark.parametrize(
    ("message", "context", "expected_type", "expected_case", "expected_tab", "expected_filter"),
    [
        ("Mở hồ sơ #128", {}, "open_case", 128, "cases", None),
        ("Xem vụ #126", {}, "open_case", 126, "cases", None),
        ("Mở hồ sơ", {"case_id": 55}, "open_case", 55, "cases", None),
        ("Lọc trace lỗi", {}, "filter_traces", None, "traces", {"abnormal_only": True}),
        ("Kiểm tra trace lỗi", {}, "filter_traces", None, "traces", {"abnormal_only": True}),
        ("Xem ngân sách Copilot", {}, "open_budget", None, "cost", None),
        ("Kiểm tra ngân sách Copilot", {}, "open_budget", None, "cost", None),
        ("Mở tab feedback", {}, "open_feedback", None, "feedback", {"open_only": True}),
        ("Xem phản hồi đang mở", {}, "open_feedback", None, "feedback", {"open_only": True}),
    ],
)
def test_local_navigation_commands_are_zero_cost_and_never_call_llm(
    message: str,
    context: dict[str, object],
    expected_type: str,
    expected_case: int | None,
    expected_tab: str | None,
    expected_filter: dict[str, bool] | None,
) -> None:
    privacy, budget, run_manager, llm = _empty_recorders()
    orchestrator = CompanionOrchestrator(privacy=privacy, budget=budget, run_manager=run_manager, llm=llm)

    response = asyncio_run(
        orchestrator.handle_message(
            message=message,
            context=CompanionContext(**context),
            actor_account_id=42,
        )
    )

    assert response.kind == "ui_action"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert response.privacy_blocked is False
    assert response.ui_action is not None
    assert response.ui_action.type == expected_type
    assert response.ui_action.action == expected_type
    assert response.ui_action.case_id == expected_case
    assert response.ui_action.tab == expected_tab
    assert response.ui_action.filter == expected_filter
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert privacy.calls == []
    assert run_manager.calls == []
    assert budget.status_calls == (1 if expected_type == "open_budget" else 0)
    if expected_type == "open_budget":
        assert response.budget is not None
        assert response.budget.month == "2026-12"
        assert "2.00" in response.reply


def test_free_conversation_uses_privacy_budget_and_llm_in_order() -> None:
    events: list[str] = []
    privacy = RecordingPrivacyGuard(events=events)
    budget = RecordingBudgetGuard(events=events)
    run_manager = RecordingRunManager()
    llm = RecordingLLM(events=events)
    provider = {"sort": "price", "max_price": {"prompt": 0.08, "completion": 0.40}, "allow_fallbacks": True}
    orchestrator = CompanionOrchestrator(
        privacy=privacy,
        budget=budget,
        run_manager=run_manager,
        llm=llm,
        provider=provider,
    )
    context = CompanionContext(
        active_tab="traces",
        case_id=128,
        trace_id=1023,
        feedback_ref={"kind": "citation", "id": 7},
        doc_id="168/2024/NĐ-CP",
        reason="het_hieu_luc",
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Vì sao hồ sơ này còn thiếu lịch sử hiệu lực?",
            context=context,
            actor_account_id=42,
        )
    )

    assert response.kind == "llm_reply"
    assert response.reply == "Hồ sơ còn thiếu lịch sử hiệu lực; cần bổ sung nguồn."
    assert response.llm_used is True
    assert response.privacy_blocked is False
    assert response.cost_usd == 0.0021
    assert events == ["privacy", "reserve", "dispatched", "llm", "settle"]
    assert len(privacy.calls) == 1
    assert privacy.calls[0]["case_id"] == 128
    assert privacy.calls[0]["trace_id"] == 1023
    guarded_text = privacy.calls[0]["message"]
    assert "Vì sao hồ sơ này còn thiếu lịch sử hiệu lực?" in guarded_text
    assert '"active_tab": "traces"' in guarded_text
    assert '"feedback_ref": {"id": 7, "kind": "citation"}' in guarded_text
    reserve_call = budget.reserve_calls[0]
    assert reserve_call["owner_kind"] == "companion_call"
    assert reserve_call["call_kind"] == "companion"
    assert reserve_call["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert reserve_call["max_tokens"] == 800
    assert reserve_call["companion_turn_id"]
    assert reserve_call["provider"] == provider
    reserve_messages = reserve_call["payload"]["messages"]
    assert [message["role"] for message in reserve_messages] == ["system", "user"]
    assert reserve_call["payload"]["provider"] == provider
    assert budget.dispatched_calls == [1]
    assert len(budget.settle_calls) == 1
    assert budget.settle_calls[0]["reservation_id"] == 1
    assert budget.settle_calls[0]["actual_cost_usd"] == 0.0021
    assert budget.settle_calls[0]["cost_unknown"] is False
    assert budget.settle_calls[0]["uncertain"] is False
    assert len(llm.calls) == 1
    llm_call = llm.calls[0]
    assert llm_call["max_tokens"] == 800
    assert llm_call["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert llm_call["reasoning_effort"] == "low"
    assert llm_call["tools"] is None
    assert llm_call["tool_choice"] is None
    assert llm_call["provider"] == provider
    messages = llm_call["messages"]
    assert [message["role"] for message in messages] == ["system", "user"]
    assert "Mức phạt nồng độ cồn" not in " ".join(message["content"] for message in messages)
    assert "feedback_ref" in messages[1]["content"]
    assert "Vì sao hồ sơ này còn thiếu lịch sử hiệu lực?" in messages[1]["content"]


@pytest.mark.parametrize(
    "message",
    [
        "Liên hệ nguyenvana@example.com giúp tôi",
        "Mức phạt nồng độ cồn khi lái xe máy là bao nhiêu?",
    ],
)
def test_privacy_block_prevents_all_outbound_calls(message: str) -> None:
    events: list[str] = []
    privacy = RecordingPrivacyGuard(
        blocked_markers=("@", "mức phạt nồng độ cồn khi lái xe máy"),
        events=events,
    )
    budget = RecordingBudgetGuard(events=events)
    llm = RecordingLLM(events=events)
    orchestrator = CompanionOrchestrator(
        privacy=privacy,
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message=message,
            context=CompanionContext(active_tab="traces", trace_id=1023),
            actor_account_id=42,
        )
    )

    assert response.kind == "privacy_blocked"
    assert response.privacy_blocked is True
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert events == ["privacy"]
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert budget.settle_calls == []


def test_privacy_guard_error_fails_closed_before_budget_or_llm() -> None:
    privacy = RecordingPrivacyGuard(error=RuntimeError("guard down"))
    budget = RecordingBudgetGuard()
    llm = RecordingLLM()
    orchestrator = CompanionOrchestrator(
        privacy=privacy,
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Tóm tắt hồ sơ này giúp tôi",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "privacy_blocked"
    assert response.privacy_blocked is True
    assert "chặn" in response.reply
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert budget.settle_calls == []


def test_budget_exhausted_degrades_to_local_commands_without_llm() -> None:
    budget = RecordingBudgetGuard(allow_reserve=False)
    llm = RecordingLLM()
    orchestrator = CompanionOrchestrator(
        privacy=RecordingPrivacyGuard(),
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Gợi ý bước đối chiếu tiếp theo cho hồ sơ này",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "budget_fallback"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert "lệnh nội bộ ($0)" in response.reply
    assert len(budget.reserve_calls) == 1
    assert budget.reserve_calls[0]["owner_kind"] == "companion_call"
    assert budget.reserve_calls[0]["call_kind"] == "companion"
    assert budget.reserve_calls[0]["max_tokens"] == 800
    assert llm.calls == []
    assert budget.settle_calls == []


def test_budget_reserve_error_fails_closed_instead_of_calling_llm() -> None:
    budget = RecordingBudgetGuard(reserve_error=RuntimeError("no verified upper bound"))
    llm = RecordingLLM()
    orchestrator = CompanionOrchestrator(
        privacy=RecordingPrivacyGuard(),
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Giải thích vì sao thiếu căn cứ",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "budget_fallback"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert llm.calls == []
    assert budget.settle_calls == []


def test_dispatch_transition_failure_stops_before_llm_and_settles_uncertain() -> None:
    budget = RecordingBudgetGuard(amount_usd=0.013, dispatch_error=RuntimeError("already dispatched"))
    llm = RecordingLLM()
    orchestrator = CompanionOrchestrator(
        privacy=RecordingPrivacyGuard(),
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Giải thích vì sao thiếu căn cứ",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "llm_error"
    assert response.llm_used is False
    assert response.cost_usd == 0.013
    assert llm.calls == []
    assert len(budget.dispatched_calls) == 1
    assert len(budget.settle_calls) == 1
    assert budget.settle_calls[0]["uncertain"] is True


def test_budget_status_error_keeps_local_command_available() -> None:
    budget = RecordingBudgetGuard(snapshot_error=RuntimeError("db down"))
    orchestrator, _, _, _, llm = _orchestrator(budget=budget)

    response = asyncio_run(
        orchestrator.handle_message(
            message="Xem ngân sách",
            context=CompanionContext(),
            actor_account_id=42,
        )
    )

    assert response.kind == "local_reply"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert llm.calls == []


def test_llm_cost_unknown_settles_conservatively_at_reserved_amount() -> None:
    budget = RecordingBudgetGuard(amount_usd=0.0175)
    llm = RecordingLLM(cost_usd=0.0, cost_unknown=True)
    orchestrator = CompanionOrchestrator(
        privacy=RecordingPrivacyGuard(),
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Tóm tắt hồ sơ giúp tôi",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "llm_reply"
    assert response.cost_usd == 0.0175
    assert budget.settle_calls[0]["actual_cost_usd"] == 0.0175
    assert budget.settle_calls[0]["cost_unknown"] is True
    assert budget.settle_calls[0]["uncertain"] is False


def test_llm_failure_settles_uncertain_without_retry_or_fallback() -> None:
    budget = RecordingBudgetGuard(amount_usd=0.02)
    llm = RecordingLLM(error=TimeoutError("timeout"))
    orchestrator = CompanionOrchestrator(
        privacy=RecordingPrivacyGuard(),
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )

    response = asyncio_run(
        orchestrator.handle_message(
            message="Giải thích vì sao chiếu theo quy định này",
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "llm_error"
    assert response.llm_used is True
    assert response.cost_usd == 0.02
    assert len(llm.calls) == 1
    assert len(budget.reserve_calls) == 1
    assert budget.dispatched_calls == [1]
    assert len(budget.settle_calls) == 1
    assert budget.settle_calls[0]["reservation_id"] == 1
    assert budget.settle_calls[0]["actual_cost_usd"] is None
    assert budget.settle_calls[0]["uncertain"] is True


@pytest.mark.parametrize(
    ("message", "context", "expected_case", "expected_branch"),
    [
        ("Điều tra #128", {}, 128, None),
        ("Điều tra hồ sơ này", {"case_id": 129}, 129, None),
        ("Điều tra #128 bằng workflow", {}, 128, "workflow"),
        ("Điều tra #128 bằng agent", {}, 128, "agent"),
    ],
)
def test_investigation_delegates_to_run_manager_with_default_or_named_branch(
    message: str,
    context: dict[str, object],
    expected_case: int,
    expected_branch: str | None,
) -> None:
    run_manager = RecordingRunManager(
        result=FakeRunRecord(run_id=7, status="running", engine_mode="workflow")
    )
    orchestrator, privacy, budget, _, llm = _orchestrator(run_manager=run_manager)

    response = asyncio_run(
        orchestrator.handle_message(
            message=message,
            context=CompanionContext(**context),
            actor_account_id=42,
        )
    )

    assert response.kind == "run_started"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert response.run is not None
    assert response.run.case_id == expected_case
    assert response.run.run_id == 7
    assert response.ui_action is not None
    assert response.ui_action.type == "open_case"
    assert response.ui_action.case_id == expected_case
    assert response.ui_action.run_id == 7
    assert run_manager.calls == [{"case_id": expected_case, "engine_mode": expected_branch}]
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert llm.calls == []


def test_investigation_without_case_id_returns_local_reply_without_calling_manager() -> None:
    run_manager = RecordingRunManager()
    orchestrator, _, _, _, llm = _orchestrator(run_manager=run_manager)

    response = asyncio_run(
        orchestrator.handle_message(
            message="Hãy điều tra giúp tôi",
            context=CompanionContext(),
            actor_account_id=42,
        )
    )

    assert response.kind == "local_reply"
    assert "hồ sơ nào" in response.reply
    assert run_manager.calls == []
    assert llm.calls == []


@pytest.mark.parametrize(
    "error",
    [
        CompanionRunBlocked("Chưa được phép chạy điều tra theo chính sách hiện tại."),
        CompanionRunConflict("Đã có một vụ đang điều tra; chỉ chạy 1 vụ tại một thời điểm."),
        EngineNotAllowedError(EnginePolicy("pending", (), None), "agent"),
        ActiveRunConflictError("Đã có một vụ điều tra đang chạy"),
    ],
)
def test_investigation_policy_errors_propagate_without_llm_or_budget(error: Exception) -> None:
    run_manager = RecordingRunManager(error=error)
    orchestrator, privacy, budget, _, llm = _orchestrator(run_manager=run_manager)

    with pytest.raises(type(error)):
        asyncio_run(
            orchestrator.handle_message(
                message="Điều tra #128 bằng agent",
                context=CompanionContext(),
                actor_account_id=42,
            )
        )

    assert len(run_manager.calls) == 1
    assert run_manager.calls[0]["engine_mode"] == "agent"
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert llm.calls == []


def test_commit_request_returns_proposed_confirmation_and_never_calls_ports() -> None:
    privacy, budget, run_manager, llm = _empty_recorders()
    orchestrator = CompanionOrchestrator(privacy=privacy, budget=budget, run_manager=run_manager, llm=llm)

    response = asyncio_run(
        orchestrator.handle_message(
            message="duyệt phiếu này và đóng feedback",
            context=CompanionContext(
                active_tab="feedback",
                case_id=128,
                feedback_ref={"kind": "citation", "id": 7},
            ),
            actor_account_id=42,
        )
    )

    assert response.kind == "proposed_confirmation"
    assert response.llm_used is False
    assert response.cost_usd == 0.0
    assert response.proposed_confirmation is not None
    assert response.proposed_confirmation.requires_admin_confirmation is True
    actions = response.proposed_confirmation.actions
    assert [action.action for action in actions] == ["approve_case", "close_feedback"]
    assert [action.kind for action in actions] == ["approve_case", "close_feedback"]
    assert response.proposed_confirmations == actions
    assert actions[0].method == "POST"
    assert actions[0].endpoint == "/api/admin/copilot/cases/128/approve"
    assert actions[0].case_id == 128
    assert actions[1].method == "POST"
    assert actions[1].endpoint == "/api/admin/copilot/feedback/citation/7/close"
    assert actions[1].feedback_kind == "citation"
    assert actions[1].feedback_id == 7
    assert actions[1].case_id == 128
    for action in actions:
        assert action.impact
        assert action.description
        assert action.missing_context == []
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert run_manager.calls == []
    assert llm.calls == []


@pytest.mark.parametrize(
    ("message", "context", "expected_action", "expected_kind", "expected_endpoint", "expected_payload"),
    [
        (
            "đính chính phiếu #128",
            {},
            "approve_amendment",
            "amend_approval",
            "/api/admin/copilot/cases/128/approve",
            {},
        ),
        (
            "đóng hồ sơ #128",
            {},
            "close_case",
            "close_case",
            "/api/admin/copilot/cases/128/close",
            {},
        ),
        (
            "khóa tài khoản #4",
            {},
            "lock_account",
            "lock_account",
            "/api/admin/accounts/4/lock",
            {"locked": True},
        ),
        (
            "mở khóa tài khoản #4",
            {},
            "unlock_account",
            "unlock_account",
            "/api/admin/accounts/4/lock",
            {"locked": False},
        ),
    ],
)
def test_other_commit_requests_only_propose_standard_endpoint(
    message: str,
    context: dict[str, object],
    expected_action: str,
    expected_kind: str,
    expected_endpoint: str,
    expected_payload: dict[str, object],
) -> None:
    privacy, budget, run_manager, llm = _empty_recorders()
    orchestrator = CompanionOrchestrator(privacy=privacy, budget=budget, run_manager=run_manager, llm=llm)

    response = asyncio_run(
        orchestrator.handle_message(
            message=message,
            context=CompanionContext(**context),
            actor_account_id=42,
        )
    )

    assert response.kind == "proposed_confirmation"
    action = response.proposed_confirmation.actions[0]
    assert action.action == expected_action
    assert action.kind == expected_kind
    assert action.method == "POST"
    assert action.endpoint == expected_endpoint
    assert action.body == expected_payload
    assert action.payload == expected_payload
    assert response.llm_used is False
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert run_manager.calls == []
    assert llm.calls == []


def test_commit_request_without_context_marks_missing_context_instead_of_executing() -> None:
    orchestrator, privacy, budget, run_manager, llm = _orchestrator()

    response = asyncio_run(
        orchestrator.handle_message(
            message="duyệt phiếu này",
            context=CompanionContext(),
            actor_account_id=42,
        )
    )

    action = response.proposed_confirmation.actions[0]
    assert action.action == "approve_case"
    assert action.endpoint is None
    assert action.missing_context == ["case_id"]
    assert llm.calls == [] and budget.reserve_calls == [] and run_manager.calls == [] and privacy.calls == []


@pytest.mark.parametrize("question", [
    "Vì sao chưa duyệt được phiếu này?", "Phiếu này đã được duyệt chưa?", "Đã đóng hồ sơ chưa?"
])
def test_negative_or_explanatory_approval_question_is_not_treated_as_commit(question: str) -> None:
    privacy, budget, run_manager, llm = _empty_recorders()
    orchestrator = CompanionOrchestrator(privacy=privacy, budget=budget, run_manager=run_manager, llm=llm)

    response = asyncio_run(
        orchestrator.handle_message(
            message=question,
            context=CompanionContext(case_id=128),
            actor_account_id=42,
        )
    )

    assert response.kind == "llm_reply"
    assert len(privacy.calls) == 1
    assert len(llm.calls) == 1


def _create_admin_and_login(client: TestClient, test_database_url: str) -> None:
    registered = client.post("/api/auth/register", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert registered.status_code == 200, registered.text
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
    client.cookies.clear()
    logged_in = client.post("/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert logged_in.status_code == 200, logged_in.text


@pytest.fixture
def companion_app(app: FastAPI) -> Iterator[FastAPI]:
    app.state.copilot_companion = None
    yield app


@pytest.fixture
def companion_client(companion_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(
        companion_app,
        client=("127.0.0.1", 50000),
        headers={"Origin": "http://localhost:5173"},
    ) as client:
        yield client


def test_endpoint_requires_admin_write_guard_csrf_and_origin(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
) -> None:
    orchestrator, _, _, _, _ = _orchestrator()
    companion_app.state.copilot_companion = orchestrator
    payload = {"message": "Mở hồ sơ #128"}

    _create_admin_and_login(companion_client, test_database_url)
    assert companion_client.post(COMPANION_PATH, json=payload).status_code == 403
    wrong_origin = companion_client.post(
        COMPANION_PATH,
        json=payload,
        headers={"Origin": "http://evil.example", **WRITE_HEADERS},
    )
    assert wrong_origin.status_code == 403
    companion_client.cookies.clear()
    unauthorized = companion_client.post(COMPANION_PATH, json=payload, headers=WRITE_HEADERS)
    assert unauthorized.status_code == 401


def test_endpoint_rejects_non_public_context_fields(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
) -> None:
    orchestrator, privacy, _, _, llm = _orchestrator()
    companion_app.state.copilot_companion = orchestrator
    _create_admin_and_login(companion_client, test_database_url)

    rejected = companion_client.post(
        COMPANION_PATH,
        json={"message": "Tóm tắt giúp tôi", "context": {"question": "câu hỏi thô"}},
        headers=WRITE_HEADERS,
    )
    assert rejected.status_code == 422
    assert privacy.calls == []
    assert llm.calls == []


def test_endpoint_returns_ui_action_and_proposed_confirmation(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
) -> None:
    orchestrator, privacy, budget, run_manager, llm = _orchestrator()
    companion_app.state.copilot_companion = orchestrator
    _create_admin_and_login(companion_client, test_database_url)

    ui_response = companion_client.post(
        COMPANION_PATH,
        json={"message": "Mở hồ sơ #128", "ui_mode": "float"},
        headers=WRITE_HEADERS,
    )
    assert ui_response.status_code == 200, ui_response.text
    body = ui_response.json()
    assert body["kind"] == "ui_action"
    assert body["ui_action"]["type"] == "open_case"
    assert body["ui_action"]["action"] == "open_case"
    assert body["llm_used"] is False
    assert body["cost_usd"] == 0.0

    commit_response = companion_client.post(
        COMPANION_PATH,
        json={
            "message": "duyệt phiếu này và đóng feedback",
            "context": {
                "active_tab": "feedback",
                "case_id": 128,
                "feedback_ref": {"kind": "rating", "id": 9},
            },
        },
        headers=WRITE_HEADERS,
    )
    assert commit_response.status_code == 200, commit_response.text
    commit_body = commit_response.json()
    assert commit_body["kind"] == "proposed_confirmation"
    assert [action["action"] for action in commit_body["proposed_confirmations"]] == [
        "approve_case",
        "close_feedback",
    ]
    assert [action["action"] for action in commit_body["proposed_confirmation"]["actions"]] == [
        "approve_case",
        "close_feedback",
    ]
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert run_manager.calls == []
    assert llm.calls == []


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (CompanionRunBlocked("Chưa được phép chạy điều tra theo chính sách hiện tại."), 403),
        (CompanionRunConflict("Đã có một vụ đang điều tra."), 409),
        (HTTPException(status_code=403, detail="Nhánh agent không được phép"), 403),
        (EngineNotAllowedError(EnginePolicy("pending", (), None), "agent"), 403),
        (ActiveRunConflictError("Đã có một vụ điều tra đang chạy"), 409),
    ],
)
def test_endpoint_propagates_run_policy_statuses(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
    error: Exception,
    expected_status: int,
) -> None:
    orchestrator, privacy, budget, _, llm = _orchestrator(run_manager=RecordingRunManager(error=error))
    companion_app.state.copilot_companion = orchestrator
    _create_admin_and_login(companion_client, test_database_url)

    response = companion_client.post(
        COMPANION_PATH,
        json={"message": "Điều tra #128"},
        headers=WRITE_HEADERS,
    )

    assert response.status_code == expected_status
    assert response.json()["detail"]
    assert privacy.calls == []
    assert budget.reserve_calls == []
    assert llm.calls == []


def test_endpoint_returns_503_when_companion_dependencies_are_not_wired(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
) -> None:
    companion_app.state.copilot_run_manager = None
    companion_app.state.llm_client = None
    _create_admin_and_login(companion_client, test_database_url)
    response = companion_client.post(
        COMPANION_PATH,
        json={"message": "Mở hồ sơ #128"},
        headers=WRITE_HEADERS,
    )
    assert response.status_code == 503


def test_endpoint_privacy_block_returns_no_llm_call(
    companion_client: TestClient,
    companion_app: FastAPI,
    test_database_url: str,
) -> None:
    privacy = RecordingPrivacyGuard(blocked_markers=("@", "câu hỏi thô chưa duyệt"))
    budget = RecordingBudgetGuard()
    llm = RecordingLLM()
    orchestrator = CompanionOrchestrator(
        privacy=privacy,
        budget=budget,
        run_manager=RecordingRunManager(),
        llm=llm,
    )
    companion_app.state.copilot_companion = orchestrator
    _create_admin_and_login(companion_client, test_database_url)

    response = companion_client.post(
        COMPANION_PATH,
        json={
            "message": "Email người dùng là nguoivan@example.com, hãy giải thích giúp tôi",
            "context": {"active_tab": "traces", "trace_id": 1023},
        },
        headers=WRITE_HEADERS,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "privacy_blocked"
    assert body["privacy_blocked"] is True
    assert body["llm_used"] is False
    assert body["cost_usd"] == 0.0
    assert len(privacy.calls) == 1
    assert budget.reserve_calls == []
    assert llm.calls == []
