"""Kiểm chứng tích hợp Companion với PrivacyGuard, BudgetGuard, RunManager và PostgreSQL thật.

Yêu cầu các module peer Ticket 03/05 đã được ghép vào cây nguồn; thiếu module phải fail loudly.
Ngoài mạng, LLM được thay bằng Fake tại biên provider. Clock được cố định để tháng ngân sách tất định.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import CopilotConfig, PipelineConfig, Settings
from traffic_law_chatbot.copilot.runtime import CopilotEngineResult, CopilotRunContext
from traffic_law_chatbot.providers.ports import Message, ToolLLMResult

COMPANION_PATH = "/api/admin/copilot/companion/message"
ADMIN_EMAIL = "companion-integration@example.com"
PASSWORD = "matkhau123"
WRITE_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
MODEL = "deepseek/deepseek-v4.1-flash-1214"
CASE_SET_ID = "companion-cases-30"
CONFIG_ID = "companion-config-approved"


class _FakeLLM:
    """Fake provider tại biên mạng; không gọi OpenRouter/HTTP."""

    def __init__(
        self,
        *,
        text: str = "Hồ sơ còn thiếu căn cứ hiệu lực; cần bổ sung nguồn.",
        cost_usd: float = 0.0021,
    ) -> None:
        self.text = text
        self.cost_usd = cost_usd
        self.calls: list[dict[str, Any]] = []

    async def complete_with_tools(self, messages: Sequence[Message], **kwargs: Any) -> ToolLLMResult:
        self.calls.append({"messages": list(messages), "kwargs": dict(kwargs)})
        return ToolLLMResult(text=self.text, cost_usd=self.cost_usd, cost_unknown=False)


class _FakeCopilotEngine:
    """Engine giả tại biên runner; không gọi LLM/tool mạng."""

    def __init__(self, *, status: str = "draft_ready") -> None:
        self.status = status
        self.calls = 0

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        self.calls += 1
        return CopilotEngineResult(
            status=self.status,  # type: ignore[arg-type]
            state=dict(context.state),
            draft={"summary": "bản nháp giả"},
            cost_usd=Decimal("0"),
            step_count=0,
            tool_call_count=0,
        )


def _report_payload(*, workflow_passes: int, agent_passes: int) -> dict[str, Any]:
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
                    "duration_ms": 10.0,
                }
                for index, case_id in enumerate(case_ids)
            ],
        }

    return {
        "schema_version": 1,
        "mode": "live",
        "status": "complete",
        "model": MODEL,
        "config_id": CONFIG_ID,
        "case_set_id": CASE_SET_ID,
        "engines": {"workflow": engine(workflow_passes), "agent": engine(agent_passes)},
    }


def _pipeline(*, report_path: str = "") -> PipelineConfig:
    return PipelineConfig(
        copilot=CopilotConfig(
            acceptance_report_path=report_path,
            approved_case_set_id=CASE_SET_ID,
            approved_config_id=CONFIG_ID,
        )
    )


def _insert_case(database_url: str, key: str = "companion-case-1") -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO copilot_cases (source_kind, schedule_key) VALUES ('schedule', %s) RETURNING id",
            (key,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _insert_trace_question(database_url: str, question: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO traces (question, status) VALUES (%s, 'answer') RETURNING id",
            (question,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _scalar(database_url: str, sql: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


@contextmanager
def _admin_client(
    database_url: str,
    *,
    pipeline: Any,
    runners: Mapping[str, Any] | None,
    llm: _FakeLLM,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
) -> Iterator[tuple[FastAPI, TestClient]]:
    app = create_app(
        settings=Settings(
            database_url=database_url,
            bootstrap_super_admin_email="",
            bootstrap_super_admin_password="",
        ),
        pipeline=pipeline,
        llm_client=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
        copilot_runners=runners,
    )
    with TestClient(
        app,
        client=("127.0.0.1", 50000),
        headers={"Origin": "http://localhost:5173"},
    ) as client:
        registered = client.post("/api/auth/register", json={"email": ADMIN_EMAIL, "password": PASSWORD})
        assert registered.status_code == 200, registered.text
        with psycopg.connect(database_url) as conn:
            conn.execute("UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
        client.cookies.clear()
        logged_in = client.post("/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD})
        assert logged_in.status_code == 200, logged_in.text
        yield app, client


def _free_chat(client: TestClient, message: str = "Giải thích vì sao hồ sơ còn thiếu căn cứ") -> Any:
    return client.post(
        COMPANION_PATH,
        json={"message": message, "context": {"active_tab": "overview"}},
        headers=WRITE_HEADERS,
    )


def test_real_route_free_conversation_uses_real_privacy_and_budget_guards(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
) -> None:
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(),
        runners={"workflow": _FakeCopilotEngine(), "agent": _FakeCopilotEngine()},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        response = _free_chat(client)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["kind"] == "llm_reply"
        assert body["reply"] == llm.text
        assert body["llm_used"] is True
        assert body["privacy_blocked"] is False
        assert body["cost_usd"] == pytest.approx(0.0021)
        assert len(llm.calls) == 1
        call = llm.calls[0]
        assert call["kwargs"]["max_tokens"] == 800
        assert call["kwargs"]["reasoning_effort"] == "low"
        assert call["kwargs"]["model"] == MODEL
        assert call["kwargs"]["tools"] is None
        assert call["kwargs"]["tool_choice"] is None
        assert [message.role for message in call["messages"]] == ["system", "user"]
        assert "Giải thích vì sao hồ sơ còn thiếu căn cứ" in call["messages"][1].content
        assert '"active_tab": "overview"' in call["messages"][1].content

        with psycopg.connect(test_database_url) as conn:
            reservation = conn.execute(
                "SELECT owner_kind, call_state, companion_turn_id, run_id, amount_usd, actual_usd, settled_at "
                "FROM copilot_budget_reservations"
            ).fetchone()
            month = conn.execute("SELECT month, spent_usd, reserved_usd FROM copilot_budget_months").fetchone()
        assert reservation is not None
        assert reservation[0] == "companion_call"
        assert reservation[1] == "completed"
        assert reservation[2]
        assert reservation[3] is None
        assert Decimal(str(reservation[4])) > 0
        assert Decimal(str(reservation[5])) == Decimal("0.002100")
        assert reservation[6] is not None
        assert month is not None
        assert month[0] == "2026-12"
        assert Decimal(str(month[1])) == Decimal("0.002100")
        assert Decimal(str(month[2])) == Decimal("0.000000")


def test_real_route_privacy_guard_blocks_email_and_unapproved_trace_question(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
) -> None:
    question = "Tôi bị phạt nồng độ cồn 0,25 miligam trên một lít khí thở thì mức phạt là bao nhiêu?"
    trace_id = _insert_trace_question(test_database_url, question)
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(),
        runners={"workflow": _FakeCopilotEngine(), "agent": _FakeCopilotEngine()},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        email_response = client.post(
            COMPANION_PATH,
            json={
                "message": "Giải thích giúp tôi đoạn văn có email nguyenvan@example.com này",
                "context": {"active_tab": "feedback", "case_id": 55},
            },
            headers=WRITE_HEADERS,
        )
        trace_response = client.post(
            COMPANION_PATH,
            json={
                "message": f"Admin hỏi lại: {question}",
                "context": {"active_tab": "traces", "trace_id": trace_id},
            },
            headers=WRITE_HEADERS,
        )

        for response in (email_response, trace_response):
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["kind"] == "privacy_blocked"
            assert body["privacy_blocked"] is True
            assert body["llm_used"] is False
            assert body["cost_usd"] == 0.0
        assert llm.calls == []
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0


def test_real_route_pending_policy_blocks_investigation_but_allows_local_and_free_chat(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
) -> None:
    case_id = _insert_case(test_database_url)
    workflow = _FakeCopilotEngine()
    agent = _FakeCopilotEngine()
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(report_path=""),
        runners={"workflow": workflow, "agent": agent},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        blocked = client.post(
            COMPANION_PATH,
            json={
                "message": f"Điều tra #{case_id}",
                "context": {"active_tab": "cases", "case_id": case_id},
            },
            headers=WRITE_HEADERS,
        )
        assert blocked.status_code == 403, blocked.text
        assert "Chưa được phép chạy điều tra AI" in blocked.json()["detail"]
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_runs") == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0
        assert workflow.calls == 0 and agent.calls == 0
        assert llm.calls == []

        local = client.post(
            COMPANION_PATH,
            json={"message": f"Mở hồ sơ #{case_id}", "context": {"active_tab": "cases"}},
            headers=WRITE_HEADERS,
        )
        assert local.status_code == 200, local.text
        assert local.json()["kind"] == "ui_action"
        assert local.json()["ui_action"]["type"] == "open_case"
        assert local.json()["ui_action"]["case_id"] == case_id
        assert local.json()["cost_usd"] == 0.0
        assert llm.calls == []

        free = _free_chat(client)
        assert free.status_code == 200, free.text
        assert free.json()["kind"] == "llm_reply"
        assert len(llm.calls) == 1
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_runs") == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 1
        assert (
            _scalar(test_database_url, "SELECT owner_kind FROM copilot_budget_reservations")
            == "companion_call"
        )


def test_real_route_manual_only_policy_blocks_investigation_without_side_effects(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
    tmp_path: Path,
) -> None:
    report = tmp_path / "manual-only.json"
    report.write_text(
        json.dumps(_report_payload(workflow_passes=20, agent_passes=20), ensure_ascii=False),
        encoding="utf-8",
    )
    case_id = _insert_case(test_database_url)
    workflow = _FakeCopilotEngine()
    agent = _FakeCopilotEngine()
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(report_path=str(report)),
        runners={"workflow": workflow, "agent": agent},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        blocked = client.post(
            COMPANION_PATH,
            json={"message": f"Điều tra #{case_id}", "context": {"active_tab": "cases"}},
            headers=WRITE_HEADERS,
        )
        assert blocked.status_code == 403, blocked.text
        assert "chỉ xử lý thủ công" in blocked.json()["detail"]
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_runs") == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0
        assert workflow.calls == 0 and agent.calls == 0
        assert llm.calls == []

        local = client.post(
            COMPANION_PATH,
            json={"message": f"Mở hồ sơ #{case_id}", "context": {"active_tab": "cases"}},
            headers=WRITE_HEADERS,
        )
        assert local.status_code == 200, local.text
        assert local.json()["ui_action"]["type"] == "open_case"


def test_real_route_accepted_policy_starts_backend_default_branch(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
    tmp_path: Path,
) -> None:
    report = tmp_path / "accepted.json"
    report.write_text(
        json.dumps(_report_payload(workflow_passes=30, agent_passes=28), ensure_ascii=False),
        encoding="utf-8",
    )
    case_id = _insert_case(test_database_url)
    workflow = _FakeCopilotEngine()
    agent = _FakeCopilotEngine()
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(report_path=str(report)),
        runners={"workflow": workflow, "agent": agent},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        response = client.post(
            COMPANION_PATH,
            json={"message": f"Điều tra #{case_id}", "context": {"active_tab": "cases"}},
            headers=WRITE_HEADERS,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["kind"] == "run_started"
        assert body["run"]["case_id"] == case_id
        assert body["run"]["engine_mode"] == "workflow"
        assert body["ui_action"]["type"] == "open_case"
        assert int(body["ui_action"]["run_id"]) > 0
        with psycopg.connect(test_database_url) as conn:
            row = conn.execute("SELECT engine_mode, status FROM copilot_runs").fetchone()
        assert row is not None
        assert row[0] == "workflow"
        assert llm.calls == []
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0


def test_real_route_commit_request_only_returns_proposal_without_writes(
    test_database_url: str,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: Any,
) -> None:
    case_id = _insert_case(test_database_url)
    workflow = _FakeCopilotEngine()
    agent = _FakeCopilotEngine()
    llm = _FakeLLM()
    with _admin_client(
        test_database_url,
        pipeline=_pipeline(),
        runners={"workflow": workflow, "agent": agent},
        llm=llm,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
    ) as (_app, client):
        response = client.post(
            COMPANION_PATH,
            json={
                "message": "duyệt phiếu này và đóng feedback",
                "context": {
                    "active_tab": "feedback",
                    "case_id": case_id,
                    "feedback_ref": {"kind": "citation", "id": 7},
                },
            },
            headers=WRITE_HEADERS,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["kind"] == "proposed_confirmation"
        assert body["llm_used"] is False
        assert body["cost_usd"] == 0.0
        assert [action["action"] for action in body["proposed_confirmations"]] == [
            "approve_case",
            "close_feedback",
        ]
        assert body["proposed_confirmations"][0]["endpoint"] == (
            f"/api/admin/copilot/cases/{case_id}/approve"
        )
        assert body["proposed_confirmations"][1]["endpoint"] == (
            "/api/admin/copilot/feedback/citation/7/close"
        )
        assert llm.calls == []
        assert workflow.calls == 0 and agent.calls == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_approvals") == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_feedback_resolutions") == 0
        assert _scalar(test_database_url, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0
