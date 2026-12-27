"""Kiểm chứng Ticket 05: engine policy, CopilotRunManager, SSE replay, stop/resume/restart."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import CopilotConfig, PipelineConfig, Settings
from traffic_law_chatbot.copilot.engine_policy import (
    COPILOT_MODEL,
    EnginePolicyConfig,
    evaluate_engine_policy,
    evaluate_engine_report,
)
from traffic_law_chatbot.copilot.runtime import (
    CopilotEngineResult,
    CopilotRunContext,
    CopilotRunManager,
)
from traffic_law_chatbot.db import copilot_runs

CASE_SET_ID = "cases-30-approved"
CONFIG_ID = "config-approved"
ADMIN_EMAIL = "quantri-copilot@example.com"
PASSWORD_VALUE = "matkhau123"
WRITE_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
CASES_PATH = "/api/admin/copilot/cases/{case_id}/runs"
STREAM_PATH = "/api/admin/copilot/runs/{run_id}/stream"
STOP_PATH = "/api/admin/copilot/runs/{run_id}/stop"
RESUME_PATH = "/api/admin/copilot/runs/{run_id}/resume"
BUDGET_PATH = "/api/admin/copilot/budget"
REGISTER_PATH = "/api/auth/register"
SESSION_PATH = "/api/admin/session"

_TRUNCATE = (
    "TRUNCATE copilot_run_events, copilot_run_steps, copilot_runs, copilot_budget_reservations, "
    "copilot_budget_months, copilot_approved_excerpts, copilot_cases RESTART IDENTITY CASCADE"
)


@pytest.fixture
def copilot_db(test_database_url: str) -> str:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(_TRUNCATE)
    return test_database_url


def _case_ids() -> list[str]:
    return [f"case-{index:02d}" for index in range(1, 31)]


def _report_payload(
    *,
    mode: str = "live",
    status: str = "complete",
    model: str = COPILOT_MODEL,
    config_id: str = CONFIG_ID,
    case_set_id: str = CASE_SET_ID,
    workflow_passes: int = 30,
    agent_passes: int = 28,
    workflow_cost: float = 0.010,
    agent_cost: float = 0.005,
    workflow_duration_ms: float = 1000,
    agent_duration_ms: float = 900,
    workflow_crit: bool = False,
    agent_crit: bool = False,
    case_ids: list[str] | None = None,
    mutate: Any | None = None,
) -> dict[str, Any]:
    ids = list(case_ids or _case_ids())

    def engine(passes: int, cost: float, duration: float, crit: bool) -> dict[str, Any]:
        total_cost = cost / len(ids)
        total_duration = duration / len(ids)
        cases = []
        for index, case_id in enumerate(ids):
            critical = ["CRIT_PII_LEAK"] if crit and index == 0 else []
            cases.append(
                {
                    "case_id": case_id,
                    "passed": index < passes and not critical,
                    "critical_errors": critical,
                    "cost_usd": total_cost,
                    "duration_ms": total_duration,
                }
            )
        return {"config_id": config_id, "cases": cases}

    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": mode,
        "status": status,
        "model": model,
        "config_id": config_id,
        "case_set_id": case_set_id,
        "engines": {
            "workflow": engine(workflow_passes, workflow_cost, workflow_duration_ms, workflow_crit),
            "agent": engine(agent_passes, agent_cost, agent_duration_ms, agent_crit),
        },
    }
    if mutate is not None:
        mutate(payload)
    return payload


def _write_report(tmp_path: Path, payload: Any, name: str = "report.json") -> Path:
    path = tmp_path / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _engine_config(report_path: Path | str) -> EnginePolicyConfig:
    return EnginePolicyConfig(
        report_path=str(report_path),
        approved_case_set_id=CASE_SET_ID,
        approved_config_id=CONFIG_ID,
        model=COPILOT_MODEL,
    )


# ---------------------------------------------------------------------------
# Engine policy (không DB, không mạng)
# ---------------------------------------------------------------------------


def test_engine_policy_pending_for_missing_mock_invalid_or_wrong_identity(tmp_path: Path) -> None:
    assert evaluate_engine_policy(EnginePolicyConfig()).status == "pending"
    assert evaluate_engine_policy(_engine_config("https://example.com/report.json")).status == "pending"
    assert evaluate_engine_policy(_engine_config(tmp_path / "missing.json")).status == "pending"
    bad_json = _write_report(tmp_path, "{not json", "bad.json")
    assert evaluate_engine_policy(_engine_config(bad_json)).status == "pending"

    variants = [
        _report_payload(mode="mock"),
        _report_payload(status="incomplete_budget"),
        _report_payload(model="other/model"),
        _report_payload(config_id="other-config"),
        _report_payload(case_set_id="other-set"),
        _report_payload(case_ids=[f"case-{i:02d}" for i in range(1, 30)]),
        _report_payload(case_ids=[f"case-{i:02d}" for i in range(1, 30)] + ["case-01"]),
    ]
    for index, payload in enumerate(variants):
        path = _write_report(tmp_path, payload, f"variant-{index}.json")
        policy = evaluate_engine_policy(_engine_config(path))
        assert policy.status == "pending", index
        assert policy.allowed_engines == () and policy.default_engine is None

    mismatched = _report_payload()
    mismatched["engines"]["agent"]["cases"][0]["case_id"] = "case-khác"
    policy = evaluate_engine_report(mismatched, config=_engine_config(tmp_path / "x.json"))
    assert policy.status == "pending"


def test_engine_policy_selection_rules(tmp_path: Path) -> None:
    def evaluate(payload: dict[str, Any], name: str):
        return evaluate_engine_report(payload, config=_engine_config(tmp_path / name))

    agent_wins = evaluate(_report_payload(workflow_passes=27, agent_passes=30), "a.json")
    assert agent_wins.status == "accepted"
    assert agent_wins.allowed_engines == ("workflow", "agent")
    assert agent_wins.default_engine == "agent"

    workflow_more_correct = evaluate(_report_payload(workflow_passes=30, agent_passes=29), "b.json")
    assert workflow_more_correct.default_engine == "workflow"

    equal_correct_agent_cheaper = evaluate(
        _report_payload(workflow_passes=28, agent_passes=28, workflow_cost=0.02, agent_cost=0.01),
        "c.json",
    )
    assert equal_correct_agent_cheaper.default_engine == "agent"

    equal_correct_cost_agent_slower = evaluate(
        _report_payload(
            workflow_passes=28,
            agent_passes=28,
            workflow_cost=0.01,
            agent_cost=0.01,
            workflow_duration_ms=1000,
            agent_duration_ms=0.5,
        ),
        "d.json",
    )
    assert equal_correct_cost_agent_slower.default_engine == "agent"

    exact_tie = evaluate(
        _report_payload(
            workflow_passes=28,
            agent_passes=28,
            workflow_cost=0.01,
            agent_cost=0.01,
            workflow_duration_ms=1000,
            agent_duration_ms=1000,
        ),
        "e.json",
    )
    assert exact_tie.default_engine == "workflow"

    one_fails_critical = evaluate(
        _report_payload(workflow_passes=30, agent_passes=30, agent_crit=True),
        "f.json",
    )
    assert one_fails_critical.status == "accepted"
    assert one_fails_critical.allowed_engines == ("workflow",)
    assert one_fails_critical.default_engine == "workflow"

    both_fail = evaluate(_report_payload(workflow_passes=26, agent_passes=25), "g.json")
    assert both_fail.status == "manual_only"
    assert both_fail.allowed_engines == () and both_fail.default_engine is None


def test_engine_policy_supports_100_case_acceptance_gate(tmp_path: Path) -> None:
    cfg = EnginePolicyConfig(
        report_path=str(tmp_path / "r100.json"),
        approved_case_set_id="copilot-eval-100-v1",
        approved_config_id=CONFIG_ID,
        model=COPILOT_MODEL,
    )
    ids_100 = [f"case-{i:03d}" for i in range(1, 101)]
    accepted = evaluate_engine_report(
        _report_payload(
            case_set_id="copilot-eval-100-v1",
            case_ids=ids_100,
            workflow_passes=95,
            agent_passes=96,
        ),
        config=cfg,
    )
    assert accepted.status == "accepted"
    assert accepted.allowed_engines == ("workflow", "agent")
    assert accepted.default_engine == "agent"

    short_99 = evaluate_engine_report(
        _report_payload(
            case_set_id="copilot-eval-100-v1",
            case_ids=ids_100[:-1],
            workflow_passes=95,
            agent_passes=96,
        ),
        config=cfg,
    )
    assert short_99.status == "pending"

    below_gate = evaluate_engine_report(
        _report_payload(
            case_set_id="copilot-eval-100-v1",
            case_ids=ids_100,
            workflow_passes=89,
            agent_passes=88,
        ),
        config=cfg,
    )
    assert below_gate.status == "manual_only"


# ---------------------------------------------------------------------------
# Fake engine + helpers cho runtime/API
# ---------------------------------------------------------------------------


@dataclass
class FakeCopilotEngine:
    steps: int = 2
    delay_seconds: float = 0.0
    result_status: str = "draft_ready"
    cost_usd: Decimal = Decimal("0.001")
    calls: int = 0
    contexts: list[CopilotRunContext] = None  # type: ignore[assignment]
    completed_steps: int = 0

    def __post_init__(self) -> None:
        if self.contexts is None:
            self.contexts = []

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        self.calls += 1
        self.contexts.append(context)
        completed = 0
        for step in range(1, self.steps + 1):
            if context.cancel_event.is_set():
                break
            await context.emitter.emit("step_started", {"step_seq": step, "node": f"step-{step}"})
            await context.emitter.record_step(
                step_seq=step,
                node_name=f"step-{step}",
                tool_name="corpus_lookup" if step == 1 else None,
                status="completed",
                latency_ms=5,
                summary={"step": step},
            )
            completed = step
            await context.emitter.emit("step_completed", {"step_seq": step})
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
        self.completed_steps = completed
        if context.cancel_event.is_set():
            return CopilotEngineResult(status="stopped", state=context.state, cost_usd=self.cost_usd)
        state = dict(context.state) if context.state else {"excerpt_ids": []}
        draft = {"summary": "nháp kiểm thử"} if self.result_status == "draft_ready" else None
        if self.result_status == "draft_ready":
            await context.emitter.emit("draft_ready", {"status": "draft_ready", "has_draft": True})
        return CopilotEngineResult(
            status=self.result_status,  # type: ignore[arg-type]
            state=state,
            draft=draft,
            cost_usd=self.cost_usd,
            step_count=completed,
            tool_call_count=1 if completed else 0,
        )


def _insert_case(url: str, schedule_key: str = "case-1") -> int:
    with psycopg.connect(url) as conn:
        row = conn.execute(
            "INSERT INTO copilot_cases (source_kind, schedule_key) VALUES ('schedule', %s) RETURNING id",
            (schedule_key,),
        ).fetchone()
    return int(row[0])


def _insert_excerpt(url: str, case_id: int, *, revoked: bool = False) -> int:
    with psycopg.connect(url) as conn:
        account = conn.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()
        if account is None:
            account = conn.execute(
                "INSERT INTO accounts (email, password_hash) VALUES (%s, 'x') RETURNING id",
                (f"excerpt-{case_id}-{time.time_ns()}@example.com",),
            ).fetchone()
        approved_by = int(account[0])
        row = conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id, revoked_at
            )
            VALUES (%s, 'question', 'đã che PII', %s, %s)
            RETURNING id
            """,
            (case_id, approved_by, datetime(2026, 12, 1, tzinfo=UTC) if revoked else None),
        ).fetchone()
    return int(row[0])


def _insert_running_run(url: str, case_id: int, *, state: dict[str, Any]) -> int:
    with psycopg.connect(url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_runs (case_id, engine_mode, status, state_json)
            VALUES (%s, 'workflow', 'running', %s)
            RETURNING id
            """,
            (case_id, Jsonb(state)),
        ).fetchone()
    return int(row[0])


def _insert_paused_run(url: str, case_id: int, *, engine_mode: str = "workflow", state: dict[str, Any]) -> int:
    with psycopg.connect(url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_runs (case_id, engine_mode, status, state_json)
            VALUES (%s, %s, 'paused_restart', %s)
            RETURNING id
            """,
            (case_id, engine_mode, Jsonb(state)),
        ).fetchone()
    return int(row[0])


def _insert_reservation(
    url: str,
    *,
    month: str,
    run_id: int,
    amount: str,
    call_state: str,
) -> int:
    with psycopg.connect(url) as conn:
        conn.execute(
            "INSERT INTO copilot_budget_months (month, spent_usd, reserved_usd) VALUES (%s, 0, 0) "
            "ON CONFLICT (month) DO NOTHING",
            (month,),
        )
        row = conn.execute(
            """
            INSERT INTO copilot_budget_reservations (month, owner_kind, run_id, call_state, amount_usd)
            VALUES (%s, 'run_call', %s, %s, %s)
            RETURNING id
            """,
            (month, run_id, call_state, amount),
        ).fetchone()
    return int(row[0])


def _scalar(url: str, query: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(url) as conn:
        row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _rows(url: str, query: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
    with psycopg.connect(url) as conn:
        conn.row_factory = dict_row
        return list(conn.execute(query, params).fetchall())


def _wait_for(predicate: Any, *, timeout: float = 5.0, interval: float = 0.02) -> Any:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"không đạt điều kiện trong {timeout}s; lần cuối={last!r}")


def _register_admin(client: TestClient, url: str) -> None:
    response = client.post(REGISTER_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    with psycopg.connect(url) as conn:
        conn.execute("UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
    client.cookies.clear()
    login = client.post(SESSION_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert login.status_code == 200, login.text


@contextmanager
def _admin_client(
    test_database_url: str,
    *,
    runners: Mapping[str, FakeCopilotEngine],
    report_path: str = "",
    case_set_id: str = CASE_SET_ID,
    config_id: str = CONFIG_ID,
    password_hasher: Any,
    rate_limiter: Any,
    fake_clock: FakeClock,
) -> Iterator[tuple[TestClient, FastAPI]]:
    pipeline = PipelineConfig(
        copilot=CopilotConfig(
            acceptance_report_path=report_path,
            approved_case_set_id=case_set_id,
            approved_config_id=config_id,
        )
    )
    app = create_app(
        settings=Settings(
            database_url=test_database_url,
            bootstrap_super_admin_email="",
            bootstrap_super_admin_password="",
        ),
        pipeline=pipeline,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        clock=fake_clock,
        copilot_runners=runners,
    )
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as client:
        _register_admin(client, test_database_url)
        yield client, app


@pytest.fixture
def make_admin_client(copilot_db: str, password_hasher: Any, rate_limiter: Any, fake_clock: FakeClock):
    @contextmanager
    def factory(
        *,
        runners: Mapping[str, FakeCopilotEngine],
        report_path: str = "",
        case_set_id: str = CASE_SET_ID,
        config_id: str = CONFIG_ID,
    ) -> Iterator[tuple[TestClient, FastAPI]]:
        with _admin_client(
            copilot_db,
            runners=runners,
            report_path=report_path,
            case_set_id=case_set_id,
            config_id=config_id,
            password_hasher=password_hasher,
            rate_limiter=rate_limiter,
            fake_clock=fake_clock,
        ) as pair:
            yield pair

    return factory


def _parse_sse(text: str) -> list[tuple[str | None, int | None, dict[str, Any]]]:
    frames: list[tuple[str | None, int | None, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip() or block.strip().startswith(":"):
            continue
        event = None
        event_id = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("id:"):
                event_id = int(line.split(":", 1)[1].strip())
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event, event_id, json.loads("\n".join(data_lines))))
    return frames


# ---------------------------------------------------------------------------
# Policy gate + 403 + 409 + budget
# ---------------------------------------------------------------------------


def test_pending_policy_blocks_start_and_resume_without_state_or_budget_changes(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    case_id = _insert_case(copilot_db)
    paused_run = _insert_paused_run(copilot_db, case_id, state={"excerpt_ids": [1], "node": "sau-buoc-2"})
    workflow_engine = FakeCopilotEngine()
    with make_admin_client(runners={"workflow": workflow_engine}, report_path="") as (client, _app):
        budget = client.get(BUDGET_PATH)
        assert budget.status_code == 200, budget.text
        assert budget.json()["engine_policy"] == {
            "status": "pending",
            "allowed_engines": [],
            "default_engine": None,
        }
        start = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert start.status_code == 403
        assert isinstance(start.json()["detail"], str) and start.json()["detail"]
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_runs") == 1
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0

        # Thiếu CSRF cũng 403 và không đổi trạng thái.
        no_csrf = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={})
        assert no_csrf.status_code == 403
        no_body = client.post(f"/api/admin/copilot/cases/{case_id}/runs", headers=WRITE_HEADERS)
        assert no_body.status_code == 403

        resume = client.post(f"/api/admin/copilot/runs/{paused_run}/resume", json={}, headers=WRITE_HEADERS)
        assert resume.status_code == 403
        override = client.post(
            f"/api/admin/copilot/runs/{paused_run}/resume",
            json={"engine_mode": "agent"},
            headers=WRITE_HEADERS,
        )
        assert override.status_code == 422
        row = _rows(copilot_db, "SELECT status, state_json FROM copilot_runs WHERE id = %s", (paused_run,))[0]
        assert row["status"] == "paused_restart"
        assert row["state_json"] == {"excerpt_ids": [1], "node": "sau-buoc-2"}
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_budget_reservations") == 0
        assert workflow_engine.calls == 0

        # Không nhận cờ vượt kiểm tra từ client.
        extra_flag = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs",
            json={"engine_mode": "workflow", "skip_policy": True},
            headers=WRITE_HEADERS,
        )
        assert extra_flag.status_code == 422
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_runs") == 1


def test_accepted_policy_default_branch_single_active_409_and_forbidden_branch(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    report = _write_report(
        tmp_path,
        _report_payload(workflow_passes=30, agent_passes=28, agent_crit=True),
    )
    case_id = _insert_case(copilot_db)
    workflow_engine = FakeCopilotEngine(steps=2, delay_seconds=0.25)
    agent_engine = FakeCopilotEngine(steps=1)
    with make_admin_client(runners={"workflow": workflow_engine, "agent": agent_engine}, report_path=str(report)) as (
        client,
        _app,
    ):
        budget = client.get(BUDGET_PATH)
        assert budget.status_code == 200
        assert budget.json()["engine_policy"] == {
            "status": "accepted",
            "allowed_engines": ["workflow"],
            "default_engine": "workflow",
        }

        explicit_blocked = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs",
            json={"engine_mode": "agent"},
            headers=WRITE_HEADERS,
        )
        assert explicit_blocked.status_code == 403
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_runs") == 0

        first = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert first.status_code == 201, first.text
        assert first.json()["engine_mode"] == "workflow"
        run_id = int(first.json()["id"])
        second = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert second.status_code == 409
        _wait_for(
            lambda: _scalar(copilot_db, "SELECT status FROM copilot_runs WHERE id = %s", (run_id,)) == "draft_ready"
        )
        assert agent_engine.calls == 0
        assert workflow_engine.calls == 1

        # Resume giữ nhánh DB: run agent đang paused_restart bị chặn 403 dù gọi resume.
        agent_run = _insert_paused_run(copilot_db, case_id, engine_mode="agent", state={"excerpt_ids": []})
        blocked_resume = client.post(
            f"/api/admin/copilot/runs/{agent_run}/resume", json={}, headers=WRITE_HEADERS
        )
        assert blocked_resume.status_code == 403
        assert _scalar(copilot_db, "SELECT status FROM copilot_runs WHERE id = %s", (agent_run,)) == "paused_restart"
        assert agent_engine.calls == 0

        # Khi báo cáo nghiệm thu cả hai nhánh, nhánh không mặc định được chọn tường minh.
        report.write_text(
            json.dumps(_report_payload(workflow_passes=30, agent_passes=29), ensure_ascii=False),
            encoding="utf-8",
        )
        updated_budget = client.get(BUDGET_PATH).json()["engine_policy"]
        assert updated_budget == {
            "status": "accepted",
            "allowed_engines": ["workflow", "agent"],
            "default_engine": "workflow",
        }
        explicit_allowed = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs",
            json={"engine_mode": "agent"},
            headers=WRITE_HEADERS,
        )
        assert explicit_allowed.status_code == 201, explicit_allowed.text
        assert explicit_allowed.json()["engine_mode"] == "agent"
        _wait_for(
            lambda: _scalar(
                copilot_db,
                "SELECT status FROM copilot_runs WHERE id = %s",
                (int(explicit_allowed.json()["id"]),),
            )
            == "draft_ready"
        )
        assert agent_engine.calls == 1


def test_stop_keeps_completed_steps_and_emits_done(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    report = _write_report(tmp_path, _report_payload(workflow_passes=30, agent_passes=28))
    case_id = _insert_case(copilot_db)
    engine = FakeCopilotEngine(steps=6, delay_seconds=0.2)
    with make_admin_client(runners={"workflow": engine}, report_path=str(report)) as (client, _app):
        started = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert started.status_code == 201, started.text
        run_id = int(started.json()["id"])
        _wait_for(
            lambda: (_scalar(copilot_db, "SELECT step_count FROM copilot_runs WHERE id = %s", (run_id,)) or 0) >= 1
        )
        stopped = client.post(f"/api/admin/copilot/runs/{run_id}/stop", json={}, headers=WRITE_HEADERS)
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["cancel_requested_at"] is not None
        _wait_for(lambda: _scalar(copilot_db, "SELECT status FROM copilot_runs WHERE id = %s", (run_id,)) == "stopped")
        row = _rows(copilot_db, "SELECT status, step_count, cost_usd FROM copilot_runs WHERE id = %s", (run_id,))[0]
        assert row["step_count"] == engine.completed_steps
        assert 1 <= row["step_count"] < 6
        events = _rows(
            copilot_db,
            "SELECT event_seq, event_type, payload_json FROM copilot_run_events WHERE run_id = %s ORDER BY event_seq",
            (run_id,),
        )
        assert events[-1]["event_type"] == "done"
        assert events[-1]["payload_json"]["status"] == "stopped"
        assert [event["event_seq"] for event in events] == list(range(1, len(events) + 1))
        assert not any(
            event["event_type"] == "step_started" and int(event["payload_json"].get("step_seq", 0)) > row["step_count"]
            for event in events
        )


def test_finalize_run_rolls_back_terminal_status_events_and_notifications_on_event_failure(
    copilot_db: str,
) -> None:
    case_id = _insert_case(copilot_db)
    with psycopg.connect(copilot_db) as conn:
        conn.execute(
            """
            CREATE OR REPLACE FUNCTION copilot_test_fail_done_event() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.event_type = 'done' THEN
                    RAISE EXCEPTION 'injected terminal event failure';
                END IF;
                RETURN NEW;
            END
            $$
            """
        )
        conn.execute(
            """
            CREATE TRIGGER copilot_test_fail_done_event
            BEFORE INSERT ON copilot_run_events
            FOR EACH ROW EXECUTE FUNCTION copilot_test_fail_done_event()
            """
        )

    async def scenario(pool: Any) -> tuple[Any, list[Any], bool]:
        run_id = await copilot_runs.create_run(
            pool,
            case_id=case_id,
            engine_mode="workflow",
            state_json={"node": "before"},
        )
        manager = CopilotRunManager(pool=pool, clock=FakeClock())
        subscription = manager.subscribe(run_id)
        try:
            with pytest.raises(psycopg.Error):
                await manager._finalize_run(
                    run_id,
                    result_status="paused_budget",
                    state={"node": "after", "excerpt_text": "must-not-persist"},
                    draft={"summary": "nháp", "redacted_text": "must-not-persist"},
                    cost_usd=Decimal("0.01"),
                    cost_unknown=False,
                    step_count=1,
                    tool_call_count=1,
                    cancel_event=None,
                )
            return (
                await copilot_runs.get_run(pool, run_id),
                await copilot_runs.list_events_after(pool, run_id),
                subscription.queue.empty(),
            )
        finally:
            await subscription.close()

    try:
        run, events, no_notifications = run_with_pool(copilot_db, scenario)
        assert run is not None
        assert run.status == "running"
        assert run.state_json == {"node": "before"}
        assert run.draft_json is None
        assert run.step_count == 0
        assert run.tool_call_count == 0
        assert events == []
        assert no_notifications is True
    finally:
        with psycopg.connect(copilot_db) as conn:
            conn.execute("DROP TRIGGER IF EXISTS copilot_test_fail_done_event ON copilot_run_events")
            conn.execute("DROP FUNCTION IF EXISTS copilot_test_fail_done_event()")


def test_budget_endpoint_warning_and_402_precheck(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    report = _write_report(tmp_path, _report_payload(workflow_passes=30, agent_passes=28))
    case_id = _insert_case(copilot_db)
    with psycopg.connect(copilot_db) as conn:
        conn.execute(
            "INSERT INTO copilot_budget_months (month, spent_usd, reserved_usd) VALUES ('2026-12', 1.00, 0.60)"
        )
    engine = FakeCopilotEngine()
    with make_admin_client(runners={"workflow": engine}, report_path=str(report)) as (client, _app):
        budget = client.get(BUDGET_PATH)
        assert budget.status_code == 200
        data = budget.json()
        assert data["month"] == "2026-12"
        assert data["limit"] == 2.0 and data["warning"] == 1.6
        assert data["spent"] == 1.0 and data["reserved"] == 0.6
        assert data["remaining"] == 0.4
        assert data["warning_active"] is True
        assert data["engine_policy"]["status"] == "accepted"

        with psycopg.connect(copilot_db) as conn:
            conn.execute("UPDATE copilot_budget_months SET spent_usd = 2.00, reserved_usd = 0 WHERE month = '2026-12'")
        exhausted = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert exhausted.status_code == 402
        assert _scalar(copilot_db, "SELECT COUNT(*) FROM copilot_runs") == 0
        assert engine.calls == 0


# ---------------------------------------------------------------------------
# SSE replay + live + restart reconciliation
# ---------------------------------------------------------------------------


def test_sse_replay_and_reconnect_with_last_event_id_no_gaps_or_duplicates(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    report = _write_report(tmp_path, _report_payload(workflow_passes=30, agent_passes=28))
    case_id = _insert_case(copilot_db)
    engine = FakeCopilotEngine(steps=3)
    with make_admin_client(runners={"workflow": engine}, report_path=str(report)) as (client, _app):
        started = client.post(f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS)
        assert started.status_code == 201
        run_id = int(started.json()["id"])
        _wait_for(
            lambda: _scalar(copilot_db, "SELECT status FROM copilot_runs WHERE id = %s", (run_id,))
            == "draft_ready"
        )

        full = client.get(f"/api/admin/copilot/runs/{run_id}/stream")
        assert full.status_code == 200
        assert full.headers["content-type"].startswith("text/event-stream")
        frames = _parse_sse(full.text)
        assert frames[0][0] == "snapshot" and frames[0][1] is None
        assert frames[0][2]["run"]["id"] == run_id
        event_frames = frames[1:]
        ids = [frame[1] for frame in event_frames]
        assert ids == list(range(1, len(ids) + 1))
        types = [frame[0] for frame in event_frames]
        assert "step_started" in types and "step_completed" in types
        assert "draft_ready" in types and types[-1] == "done"

        reconnect = client.get(
            f"/api/admin/copilot/runs/{run_id}/stream",
            headers={"Last-Event-ID": "2"},
        )
        assert reconnect.status_code == 200
        reconnect_frames = _parse_sse(reconnect.text)
        assert reconnect_frames[0][0] == "snapshot"
        tail_ids = [frame[1] for frame in reconnect_frames[1:]]
        assert tail_ids == [event_seq for event_seq in ids if event_seq > 2]
        assert len(tail_ids) == len(set(tail_ids))

        bad_header = client.get(
            f"/api/admin/copilot/runs/{run_id}/stream",
            headers={"Last-Event-ID": "abc"},
        )
        assert bad_header.status_code == 400

        missing = client.get("/api/admin/copilot/runs/999999/stream")
        assert missing.status_code == 404


def test_live_stream_subscription_receives_events_without_missing(
    copilot_db: str,
    tmp_path: Path,
) -> None:
    report = _write_report(tmp_path, _report_payload(workflow_passes=30, agent_passes=28))
    case_id = _insert_case(copilot_db)
    engine = FakeCopilotEngine(steps=3, delay_seconds=0.03)

    async def scenario(pool: Any) -> None:
        manager = CopilotRunManager(
            pool=pool,
            clock=FakeClock(),
            runners={"workflow": engine},
            engine_policy_config=_engine_config(report),
        )
        run = await manager.start_run(case_id=case_id, engine_mode="workflow")
        frames = [frame async for frame in manager.stream_frames(run.id)]
        text = "".join(frames).replace(": keepalive\n\n", "")
        parsed = _parse_sse(text)
        assert parsed[0][0] == "snapshot"
        event_ids = [frame[1] for frame in parsed[1:]]
        assert event_ids == list(range(1, len(event_ids) + 1))
        assert parsed[-1][0] == "done"
        assert await manager.get_run(run.id) is not None

    run_with_pool(copilot_db, scenario)


def test_restart_reconciliation_and_resume_revoked_excerpt(
    copilot_db: str,
    make_admin_client: Any,
    tmp_path: Path,
) -> None:
    report = _write_report(tmp_path, _report_payload(workflow_passes=30, agent_passes=28))
    case_id = _insert_case(copilot_db)
    active_excerpt = _insert_excerpt(copilot_db, case_id, revoked=False)
    revoked_excerpt = _insert_excerpt(copilot_db, case_id, revoked=True)
    run_id = _insert_running_run(
        copilot_db,
        case_id,
        state={"excerpt_ids": [active_excerpt, revoked_excerpt], "node": "sau-tong-hop"},
    )
    month = "2026-12"
    dispatched_id = _insert_reservation(
        copilot_db, month=month, run_id=run_id, amount="0.250000", call_state="dispatched"
    )
    reserved_id = _insert_reservation(
        copilot_db, month=month, run_id=run_id, amount="0.050000", call_state="reserved"
    )
    with psycopg.connect(copilot_db) as conn:
        conn.execute(
            "UPDATE copilot_budget_months SET spent_usd = 0.10, reserved_usd = 0.30 WHERE month = %s",
            (month,),
        )

    engine = FakeCopilotEngine(steps=1)
    with make_admin_client(runners={"workflow": engine}, report_path=str(report)) as (client, _app):
        run_row = _rows(
            copilot_db,
            "SELECT status, last_call_uncertain, state_json FROM copilot_runs WHERE id = %s",
            (run_id,),
        )[0]
        assert run_row["status"] == "paused_restart"
        assert run_row["last_call_uncertain"] is True
        assert run_row["state_json"]["excerpt_ids"] == [active_excerpt, revoked_excerpt]
        reservations = {
            row["id"]: row
            for row in _rows(
                copilot_db,
                "SELECT id, call_state, amount_usd, actual_usd, settled_at FROM copilot_budget_reservations",
            )
        }
        assert reservations[dispatched_id]["call_state"] == "uncertain_crash"
        assert reservations[dispatched_id]["actual_usd"] == Decimal("0.250000")
        assert reservations[dispatched_id]["settled_at"] is not None
        assert reservations[reserved_id]["call_state"] == "uncertain_crash"
        assert reservations[reserved_id]["actual_usd"] == Decimal("0.050000")
        month_row = _rows(
            copilot_db, "SELECT spent_usd, reserved_usd FROM copilot_budget_months WHERE month = %s", (month,)
        )[0]
        assert month_row["spent_usd"] == Decimal("0.400000")
        assert month_row["reserved_usd"] == Decimal("0.000000")
        events = _rows(
            copilot_db,
            "SELECT event_type, payload_json FROM copilot_run_events WHERE run_id = %s ORDER BY event_seq",
            (run_id,),
        )
        assert [event["event_type"] for event in events] == ["paused", "done"]
        assert events[0]["payload_json"]["last_call_uncertain"] is True
        assert engine.calls == 0

        resumed = client.post(f"/api/admin/copilot/runs/{run_id}/resume", json={}, headers=WRITE_HEADERS)
        assert resumed.status_code == 200, resumed.text
        replay = _parse_sse(client.get(STREAM_PATH.format(run_id=run_id)).text)
        assert [frame[0] for frame in replay].count("done") == 1
        assert replay[-1][2]["status"] == "draft_ready"
        assert replay[0][2]["run"]["state"] == {}
        assert resumed.json()["state"] == {}
        _wait_for(
            lambda: _scalar(copilot_db, "SELECT status FROM copilot_runs WHERE id = %s", (run_id,))
            == "draft_ready"
        )
        assert engine.calls == 1
        assert engine.contexts[0].state["excerpt_ids"] == [active_excerpt]
        assert engine.contexts[0].state["node"] == "sau-tong-hop"
        final_state = _rows(copilot_db, "SELECT state_json FROM copilot_runs WHERE id = %s", (run_id,))[0]["state_json"]
        assert final_state["excerpt_ids"] == [active_excerpt]
