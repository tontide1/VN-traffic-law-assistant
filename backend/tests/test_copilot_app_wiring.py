"""Kiểm chứng nối runner thật vào vòng đời `create_app` qua API/SSE.

Chỉ thay ranh giới mạng ngoài bằng `httpx.MockTransport`; mọi thứ còn lại (lifespan,
`CopilotRunManager`, policy, PrivacyGuard, budget guard, toolbox, EvidencePolicy,
migration 0001-0016) là mã và PostgreSQL thật.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.support import FakeClock
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import CopilotConfig, PipelineConfig, Settings
from traffic_law_chatbot.copilot.engine_policy import COPILOT_MODEL
from traffic_law_chatbot.copilot.runtime import CopilotEngineResult, CopilotRunContext
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

CASE_SET_ID = "app-wiring-cases"
CONFIG_ID = "app-wiring-config"
DOC_ID = "168/2024/NĐ-CP"
ARTICLE_REF = "Điều 6"
CHECK_DATE = "2026-12-25"
EXCERPT_TEXT = "Trích đoạn đã duyệt: mức phạt nồng độ cồn theo quy định."
REVOKED_EXCERPT_TEXT = "TRÍCH ĐOẠN ĐÃ THU HỒI KHÔNG ĐƯỢC GỬI"
VBPL_URL = "https://vbpl.vn/van-ban/chi-tiet/168-2024-nd-cp"
ADMIN_EMAIL = "wiring-admin@example.com"
PASSWORD_VALUE = "matkhau123"
SETTINGS_KEY = "app-wiring-settings-key"
ENV_KEY = "sk-or-v1-envenvCCCC3333qwer"
DB_KEY_1 = "sk-or-v1-alphaAAAA1111wxyz"
DB_KEY_2 = "sk-or-v1-betaBBBB2222mnop"
TAVILY_KEY = "tvly-wiring-test-key"
WRITE_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
REGISTER_PATH = "/api/auth/register"
SESSION_PATH = "/api/admin/session"
KEY_PATH = "/api/admin/settings/openrouter-key"
BUDGET_PATH = "/api/admin/copilot/budget"


@pytest.fixture(autouse=True)
def _clean_settings_table(test_database_url: str) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("TRUNCATE settings")
        conn.commit()


def _report_payload(*, workflow_passes: int = 30, agent_passes: int = 29) -> dict[str, Any]:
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
        "engines": {"workflow": engine(workflow_passes), "agent": engine(agent_passes)},
    }


def _write_report(tmp_path: Path, payload: dict[str, Any], name: str = "report.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _pipeline(report_path: Path | str) -> PipelineConfig:
    return PipelineConfig(
        copilot=CopilotConfig(
            acceptance_report_path=str(report_path),
            approved_case_set_id=CASE_SET_ID,
            approved_config_id=CONFIG_ID,
        )
    )


def _settings(test_database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=test_database_url,
        bootstrap_super_admin_email="",
        bootstrap_super_admin_password="",
        settings_key=SETTINGS_KEY,
        openrouter_api_key=ENV_KEY,
        tavily_api_key=TAVILY_KEY,
        exa_api_key="",
        copilot_model=COPILOT_MODEL,
        copilot_monthly_budget_usd=2.0,
        copilot_evidence_dir=tmp_path / "evidence",
    )


@contextmanager
def _run_app(
    *,
    test_database_url: str,
    tmp_path: Path,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
    report_path: Path | str,
    handler: Any,
    copilot_runners: Any = None,
    explicit_runners: bool = False,
) -> Iterator[tuple[TestClient, httpx.AsyncClient]]:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app_kwargs: dict[str, Any] = {
        "settings": _settings(test_database_url, tmp_path),
        "pipeline": _pipeline(report_path),
        "password_hasher": password_hasher,
        "rate_limiter": rate_limiter,
        "clock": fake_clock,
        "http_client": http_client,
    }
    if explicit_runners:
        app_kwargs["copilot_runners"] = copilot_runners
    try:
        app = create_app(**app_kwargs)
        with TestClient(
            app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}
        ) as client:
            yield client, http_client
    finally:
        asyncio.run(http_client.aclose())


def _login_super_admin(client: TestClient, test_database_url: str) -> int:
    response = client.post(REGISTER_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE accounts SET role = 'super_admin' WHERE email = %s", (ADMIN_EMAIL,))
        account_id = int(conn.execute("SELECT id FROM accounts WHERE email = %s", (ADMIN_EMAIL,)).fetchone()[0])
        conn.commit()
    client.cookies.clear()
    login = client.post(SESSION_PATH, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert login.status_code == 200, login.text
    return account_id


def _seed_case(test_database_url: str, account_id: int) -> tuple[int, int, int]:
    history_fact = {
        "target_doc_id": DOC_ID,
        "target_scope_level": "article",
        "target_provision_ref": ARTICLE_REF,
        "locator": ARTICLE_REF,
        "effect": "unchanged",
        "history_through": CHECK_DATE,
        "origin": "admin",
    }
    with psycopg.connect(test_database_url) as conn:
        case_id = int(
            conn.execute(
                """
                INSERT INTO copilot_cases (
                    source_kind, schedule_key, target_doc_id, target_scope_level,
                    target_provision_ref, check_as_of_date, status
                )
                VALUES ('schedule', 'app-wiring-case', %s, 'article', %s, %s, 'open')
                RETURNING id
                """,
                (DOC_ID, ARTICLE_REF, CHECK_DATE),
            ).fetchone()[0]
        )
        excerpt_id = int(
            conn.execute(
                """
                INSERT INTO copilot_approved_excerpts (
                    case_id, source_field, redacted_text, approved_by_account_id
                )
                VALUES (%s, 'citation_reason', %s, %s)
                RETURNING id
                """,
                (case_id, EXCERPT_TEXT, account_id),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id, revoked_at
            )
            VALUES (%s, 'citation_reason', %s, %s, now())
            """,
            (case_id, REVOKED_EXCERPT_TEXT, account_id),
        )
        history_id = int(
            conn.execute(
                """
                INSERT INTO copilot_evidences (
                    case_id, source_origin, evidence_kind, facts_json
                )
                VALUES (%s, 'admin_manual', 'effectivity_history', %s)
                RETURNING id
                """,
                (case_id, Jsonb([history_fact])),
            ).fetchone()[0]
        )
        conn.commit()
    return case_id, excerpt_id, history_id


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


def _rows(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> list[dict[str, Any]]:
    with psycopg.connect(test_database_url) as conn:
        conn.row_factory = dict_row
        return list(conn.execute(query, params).fetchall())


def _scalar(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _start_and_stream(
    client: TestClient,
    test_database_url: str,
    case_id: int,
    *,
    engine_mode: str | None = None,
    expect_mode: str,
    expect_draft: bool = True,
) -> tuple[int, list[tuple[str | None, int | None, dict[str, Any]]]]:
    body = {} if engine_mode is None else {"engine_mode": engine_mode}
    started = client.post(
        f"/api/admin/copilot/cases/{case_id}/runs", json=body, headers=WRITE_HEADERS
    )
    assert started.status_code == 201, started.text
    run = started.json()
    assert run["engine_mode"] == expect_mode
    run_id = int(run["id"])

    stream = client.get(f"/api/admin/copilot/runs/{run_id}/stream")
    assert stream.status_code == 200, stream.text
    assert stream.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream.text)
    assert frames[0][0] == "snapshot"
    assert frames[0][2]["run"]["id"] == run_id
    event_frames = frames[1:]
    assert [frame[1] for frame in event_frames] == list(range(1, len(event_frames) + 1))
    event_types = [frame[0] for frame in event_frames]
    assert event_types[-1] == "done"
    if expect_draft:
        assert "draft_ready" in event_types
    assert "error" not in event_types

    stored = _rows(
        test_database_url,
        "SELECT status, draft_json FROM copilot_runs WHERE id = %s",
        (run_id,),
    )[0]
    assert stored["status"] == "draft_ready"
    if expect_draft:
        assert stored["draft_json"]["verdict"] == "verified_no_change"
        assert stored["draft_json"]["policy_violations"] == []
    return run_id, frames


def test_default_wiring_runs_both_engines_rotates_db_key_and_replays_sse(
    test_database_url: str,
    tmp_path: Path,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    report = _write_report(tmp_path, _report_payload())
    openrouter_requests: list[dict[str, Any]] = []
    search_auths: list[str] = []
    seen_urls: list[str] = []
    history_id: int | None = None
    draft: dict[str, Any] = {}
    agent_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal agent_calls
        seen_urls.append(str(request.url))
        auth = request.headers.get("Authorization")
        if request.url.host == "api.tavily.com":
            assert request.url.path == "/search"
            assert auth == f"Bearer {TAVILY_KEY}"
            search_auths.append(str(auth))
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": VBPL_URL,
                            "title": "Văn bản chính thức",
                            "content": "Trang thông tin văn bản trên vbpl.vn",
                            "score": 0.9,
                        }
                    ]
                },
            )
        if request.url.host == "openrouter.ai" and request.url.path == "/api/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            assert body["temperature"] == 0
            assert body["model"] == COPILOT_MODEL
            assert "provider" in body and "max_price" in body["provider"]
            openrouter_requests.append({"auth": auth, "body": body})
            if "tools" in body:
                agent_calls += 1
                messages = body["messages"]
                has_tool_result = any(message.get("role") == "tool" for message in messages)
                if not has_tool_result:
                    message = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call-inspect",
                                "type": "function",
                                "function": {"name": "inspect_case_context", "arguments": "{}"},
                            }
                        ],
                    }
                    finish_reason = "tool_calls"
                else:
                    args = {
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
                    message = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call-submit",
                                "type": "function",
                                "function": {
                                    "name": "submit_draft",
                                    "arguments": json.dumps(args, ensure_ascii=False),
                                },
                            }
                        ],
                    }
                    finish_reason = "tool_calls"
            else:
                assert "response_format" in body
                message = {
                    "role": "assistant",
                    "content": json.dumps(draft, ensure_ascii=False),
                }
                finish_reason = "stop"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": message, "finish_reason": finish_reason}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001},
                },
            )
        raise AssertionError(f"Unexpected external request: {request.method} {request.url}")

    with _run_app(
        test_database_url=test_database_url,
        tmp_path=tmp_path,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
        report_path=report,
        handler=handler,
    ) as (client, _http_client):
        account_id = _login_super_admin(client, test_database_url)
        case_id, excerpt_id, history_id = _seed_case(test_database_url, account_id)
        draft = {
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

        # Lượt 1: policy accepted, runner mặc định workflow, khoá env fallback.
        workflow_run = _start_and_stream(
            client, test_database_url, case_id, expect_mode="workflow"
        )[0]
        # Lượt 2: xoay khoá DB lần 1 rồi chạy nhánh agent mặc định.
        saved = client.put(KEY_PATH, json={"key": DB_KEY_1}, headers=WRITE_HEADERS)
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1
        agent_run_1 = _start_and_stream(
            client, test_database_url, case_id, engine_mode="agent", expect_mode="agent"
        )[0]
        # Lượt 3-4: xoay khoá DB lần 2; cả workflow và agent đều dùng khoá mới ngay.
        saved = client.put(KEY_PATH, json={"key": DB_KEY_2}, headers=WRITE_HEADERS)
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 2
        workflow_run_2 = _start_and_stream(
            client, test_database_url, case_id, expect_mode="workflow"
        )[0]
        agent_run_2 = _start_and_stream(
            client, test_database_url, case_id, engine_mode="agent", expect_mode="agent"
        )[0]

        budget = client.get(BUDGET_PATH)
        assert budget.status_code == 200, budget.text
        budget_body = budget.json()
        assert budget_body["engine_policy"] == {
            "status": "accepted",
            "allowed_engines": ["workflow", "agent"],
            "default_engine": "workflow",
        }
        assert budget_body["spent"] == pytest.approx(0.006)
        assert budget_body["reserved"] == 0.0
        assert budget_body["warning_active"] is False

    # Không request nào ra ngoài hai host đã mock; không chạm fetcher/congbao.
    assert seen_urls
    assert all(
        url.startswith("https://api.tavily.com/search")
        or url.startswith("https://openrouter.ai/api/v1/chat/completions")
        for url in seen_urls
    )
    assert search_auths and set(search_auths) == {f"Bearer {TAVILY_KEY}"}
    assert not any("congbao" in url for url in seen_urls)

    # Khoá hiệu lực và xoay DB được runner mặc định phân giải theo từng run.
    assert [request["auth"] for request in openrouter_requests] == [
        f"Bearer {ENV_KEY}",
        f"Bearer {DB_KEY_1}",
        f"Bearer {DB_KEY_1}",
        f"Bearer {DB_KEY_2}",
        f"Bearer {DB_KEY_2}",
        f"Bearer {DB_KEY_2}",
    ]
    assert agent_calls == 4

    # PrivacyGuard: chỉ trích đoạn còn hiệu lực được gửi; không lộ email/PII nội bộ.
    for request in openrouter_requests:
        serialized = json.dumps(request["body"], ensure_ascii=False)
        assert EXCERPT_TEXT in serialized
        assert REVOKED_EXCERPT_TEXT not in serialized
        assert ADMIN_EMAIL not in serialized

    runs = _rows(
        test_database_url,
        "SELECT id, engine_mode, status, state_json, draft_json, cost_usd FROM copilot_runs ORDER BY id",
    )
    assert [(run["id"], run["engine_mode"]) for run in runs] == [
        (workflow_run, "workflow"),
        (agent_run_1, "agent"),
        (workflow_run_2, "workflow"),
        (agent_run_2, "agent"),
    ]
    for run in runs:
        assert run["status"] == "draft_ready"
        assert run["state_json"]["excerpt_ids"] == [excerpt_id]
        assert run["draft_json"]["verdict"] == "verified_no_change"
        assert float(run["cost_usd"]) > 0

    blocked = _rows(
        test_database_url,
        "SELECT run_id, url, excerpt_text FROM copilot_evidences "
        "WHERE evidence_kind = 'blocked_or_unreadable' ORDER BY id",
    )
    assert blocked
    assert {row["run_id"] for row in blocked} == {workflow_run, workflow_run_2}
    assert all(row["url"] == VBPL_URL and row["excerpt_text"] == "source_blocked_waf" for row in blocked)
    assert _scalar(
        test_database_url,
        "SELECT count(*) FROM copilot_evidences WHERE evidence_kind = 'full_text'",
    ) == 0

    reservations = _rows(
        test_database_url,
        "SELECT owner_kind, run_id, call_state, actual_usd "
        "FROM copilot_budget_reservations ORDER BY id",
    )
    assert len(reservations) == 6
    assert all(row["owner_kind"] == "run_call" and row["call_state"] == "completed" for row in reservations)
    assert Counter(row["run_id"] for row in reservations) == {
        workflow_run: 1,
        agent_run_1: 2,
        workflow_run_2: 1,
        agent_run_2: 2,
    }
    assert all(abs(float(row["actual_usd"]) - 0.001) < 1e-9 for row in reservations)


def test_default_wiring_blocks_pending_and_manual_only_without_provider_calls(
    test_database_url: str,
    tmp_path: Path,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    report = tmp_path / "acceptance.json"
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        raise AssertionError(f"Không được gọi mạng ngoài khi policy chặn: {request.url}")

    with _run_app(
        test_database_url=test_database_url,
        tmp_path=tmp_path,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
        report_path=report,
        handler=handler,
    ) as (client, _http_client):
        account_id = _login_super_admin(client, test_database_url)
        case_id, _excerpt_id, _history_id = _seed_case(test_database_url, account_id)

        pending = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS
        )
        assert pending.status_code == 403
        assert client.get(BUDGET_PATH).json()["engine_policy"]["status"] == "pending"

        report.write_text(
            json.dumps(_report_payload(workflow_passes=26, agent_passes=25), ensure_ascii=False),
            encoding="utf-8",
        )
        manual_only = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS
        )
        assert manual_only.status_code == 403
        assert client.get(BUDGET_PATH).json()["engine_policy"]["status"] == "manual_only"
        assert _scalar(test_database_url, "SELECT count(*) FROM copilot_runs") == 0
        assert requests == []


class _StaticRunner:
    def __init__(self) -> None:
        self.calls = 0

    async def run(self, context: CopilotRunContext) -> CopilotEngineResult:
        self.calls += 1
        await context.emitter.emit("step_started", {"step_seq": 1, "node": "static"})
        await context.emitter.record_step(
            step_seq=1,
            node_name="static",
            status="completed",
            summary={"ok": True},
        )
        return CopilotEngineResult(
            status="draft_ready",
            state={},
            draft={"verdict": "unverified", "policy_violations": [], "missing_items": []},
            cost_usd=0.0,
            step_count=1,
            tool_call_count=0,
        )


def test_real_app_preserves_explicit_runner_mapping_and_empty_disables_defaults(
    test_database_url: str,
    tmp_path: Path,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    report = _write_report(tmp_path, _report_payload())
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        raise AssertionError(f"Không được gọi mạng ngoài với runner tiêm: {request.url}")

    custom = _StaticRunner()
    with _run_app(
        test_database_url=test_database_url,
        tmp_path=tmp_path,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
        report_path=report,
        handler=handler,
        copilot_runners={"workflow": custom},
        explicit_runners=True,
    ) as (client, _http_client):
        account_id = _login_super_admin(client, test_database_url)
        case_id, _excerpt_id, _history_id = _seed_case(test_database_url, account_id)
        started = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS
        )
        assert started.status_code == 201, started.text
        run_id = int(started.json()["id"])
        stream = client.get(f"/api/admin/copilot/runs/{run_id}/stream")
        assert stream.status_code == 200
        frames = _parse_sse(stream.text)
        assert frames[0][0] == "snapshot" and frames[-1][0] == "done"
        assert custom.calls == 1
        assert _scalar(test_database_url, "SELECT status FROM copilot_runs WHERE id = %s", (run_id,)) == "draft_ready"

        blocked_agent = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs",
            json={"engine_mode": "agent"},
            headers=WRITE_HEADERS,
        )
        assert blocked_agent.status_code == 503
        assert custom.calls == 1
        assert requests == []


def test_real_app_explicit_empty_mapping_keeps_engines_disabled(
    test_database_url: str,
    tmp_path: Path,
    password_hasher: PasswordHasher,
    rate_limiter: RateLimiter,
    fake_clock: FakeClock,
) -> None:
    report = _write_report(tmp_path, _report_payload())
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        raise AssertionError(f"Không được gọi mạng ngoài khi runner bị tắt: {request.url}")

    with _run_app(
        test_database_url=test_database_url,
        tmp_path=tmp_path,
        password_hasher=password_hasher,
        rate_limiter=rate_limiter,
        fake_clock=fake_clock,
        report_path=report,
        handler=handler,
        copilot_runners={},
        explicit_runners=True,
    ) as (client, _http_client):
        account_id = _login_super_admin(client, test_database_url)
        case_id, _excerpt_id, _history_id = _seed_case(test_database_url, account_id)
        response = client.post(
            f"/api/admin/copilot/cases/{case_id}/runs", json={}, headers=WRITE_HEADERS
        )
        assert response.status_code == 503
        assert _scalar(test_database_url, "SELECT count(*) FROM copilot_runs") == 0
        assert requests == []
