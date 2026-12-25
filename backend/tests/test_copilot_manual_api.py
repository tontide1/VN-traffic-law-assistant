"""Hợp đồng API vận hành thủ công Admin Copilot (Ticket 02, AC01/AC03/AC05/AC08)."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from tests.support import DOC_WITH_TITLE, FakeClock, run_with_pool
from traffic_law_chatbot.copilot.schedule import sync_schedule

ADMIN_EMAIL = "quantri@example.com"
PASSWORD_VALUE = "matkhau123"
CHECK_DATE = "2026-12-06"
CASE_TABLES = (
    "copilot_feedback_resolutions, copilot_approval_evidences, copilot_approvals, "
    "copilot_evidences, copilot_run_events, copilot_run_steps, copilot_runs, "
    "copilot_approved_excerpts, copilot_cases"
)
EXPECTED_CSV_FIELDS = [
    "due",
    "doc_id",
    "title",
    "frozen_on",
    "issued",
    "effective",
    "snapshot_status",
    "indexed",
    "loaded",
    "reviewer",
    "source_url",
    "checked_on",
    "observed_status",
    "related_document",
    "effective_change_on",
    "evidence",
    "action",
    "approved_by",
    "approved_on",
]
CHUNK_ID = f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi"


@pytest.fixture(autouse=True)
def clean_copilot_tables(test_database_url: str) -> Iterator[None]:
    _execute(test_database_url, f"TRUNCATE {CASE_TABLES} RESTART IDENTITY CASCADE")
    try:
        yield
    finally:
        _execute(test_database_url, f"TRUNCATE {CASE_TABLES} RESTART IDENTITY CASCADE")


def _execute(database_url: str, query: str, params: tuple[object, ...] = ()) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(query, params)


def _scalar(database_url: str, query: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(query, params).fetchone()
    return row[0] if row else None


def _rows(database_url: str, query: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return list(conn.execute(query, params).fetchall())


def _csrf() -> dict[str, str]:
    return {"X-Requested-With": "XMLHttpRequest"}


def _make_admin(client: TestClient, database_url: str) -> int:
    response = client.post("/api/auth/register", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    _execute(database_url, "UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
    client.cookies.clear()
    login = client.post("/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert login.status_code == 200, login.text
    return int(_scalar(database_url, "SELECT id FROM accounts WHERE email = %s", (ADMIN_EMAIL,)))


def _insert_trace(database_url: str, *, question: str = "câu hỏi thô?") -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO traces (question, status, intent, degraded, cost_usd, latency_ms, detail, created_at)
            VALUES (%s, 'answer', 'hoi_phap_luat', false, %s, 120, %s, %s)
            RETURNING id
            """,
            (
                question,
                Decimal("0.001"),
                Jsonb({}),
                datetime(2026, 12, 5, 8, 0, tzinfo=UTC),
            ),
        ).fetchone()
    return int(row[0])


def _insert_run(
    database_url: str,
    case_id: int,
    *,
    engine_mode: str = "agent",
    status: str = "paused_restart",
    step_count: int = 3,
    tool_call_count: int = 1,
    cost_usd: str = "0.125000",
    cost_unknown: bool = True,
    last_call_uncertain: bool = True,
    state_json: dict[str, Any] | None = None,
    draft_json: dict[str, Any] | None = None,
    cancel_requested_at: datetime | None = None,
) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_runs (
                case_id, engine_mode, status, step_count, tool_call_count, cost_usd,
                cost_unknown, last_call_uncertain, state_json, draft_json, cancel_requested_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                case_id,
                engine_mode,
                status,
                step_count,
                tool_call_count,
                Decimal(cost_usd),
                cost_unknown,
                last_call_uncertain,
                Jsonb(state_json or {}),
                Jsonb(draft_json) if draft_json is not None else None,
                cancel_requested_at,
            ),
        ).fetchone()
    return int(row[0])


def _insert_rating(database_url: str, trace_id: int, *, feedback_id: int | None = None, rating: int = -1) -> int:
    with psycopg.connect(database_url) as conn:
        if feedback_id is None:
            row = conn.execute(
                "INSERT INTO feedback (trace_id, rating, note, created_at) VALUES (%s, %s, %s, %s) RETURNING id",
                (trace_id, rating, "phản hồi đánh giá", datetime(2026, 12, 5, 8, 1, tzinfo=UTC)),
            ).fetchone()
        else:
            row = conn.execute(
                """
                INSERT INTO feedback (id, trace_id, rating, note, created_at)
                OVERRIDING SYSTEM VALUE
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (feedback_id, trace_id, rating, "phản hồi đánh giá", datetime(2026, 12, 5, 8, 1, tzinfo=UTC)),
            ).fetchone()
    return int(row[0])


def _insert_citation(
    database_url: str,
    trace_id: int,
    *,
    feedback_id: int | None = None,
    chunk_id: str = CHUNK_ID,
    reason: str = "het_hieu_luc",
) -> int:
    with psycopg.connect(database_url) as conn:
        if feedback_id is None:
            row = conn.execute(
                """
                INSERT INTO citation_reports (trace_id, chunk_id, reason, note, created_at)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (trace_id, chunk_id, reason, "báo lỗi trích dẫn", datetime(2026, 12, 5, 8, 2, tzinfo=UTC)),
            ).fetchone()
        else:
            row = conn.execute(
                """
                INSERT INTO citation_reports (id, trace_id, chunk_id, reason, note, created_at)
                OVERRIDING SYSTEM VALUE
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (feedback_id, trace_id, chunk_id, reason, "báo lỗi trích dẫn", datetime(2026, 12, 5, 8, 2, tzinfo=UTC)),
            ).fetchone()
    return int(row[0])


def _open_case_from_citation(
    client: TestClient,
    database_url: str,
    *,
    doc_id: str = DOC_WITH_TITLE,
    check_date: str = CHECK_DATE,
) -> tuple[int, int, int]:
    trace_id = _insert_trace(database_url)
    feedback_id = _insert_citation(database_url, trace_id)
    response = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={
            "feedback_kind": "citation",
            "feedback_id": feedback_id,
            "target_doc_id": doc_id,
            "check_as_of_date": check_date,
        },
        headers=_csrf(),
    )
    assert response.status_code == 200, response.text
    return int(response.json()["id"]), trace_id, feedback_id


def _manual_fact(
    *,
    doc_id: str = DOC_WITH_TITLE,
    scope: str = "document",
    ref: str | None = None,
    locator: str = "trang 1",
    effect: str = "unchanged",
    effective_on: str | None = None,
    history_through: str | None = None,
) -> dict[str, Any]:
    return {
        "target_doc_id": doc_id,
        "target_scope_level": scope,
        "target_provision_ref": ref,
        "locator": locator,
        "effect": effect,
        "effective_on": effective_on,
        "history_through": history_through,
    }


def _add_evidence(
    client: TestClient,
    case_id: int,
    *,
    kind: str,
    facts: list[dict[str, Any]] | None = None,
    excerpt: str | None = "Trích đoạn nguồn",
    url: str | None = "https://congbao.chinhphu.vn/van-ban/test.htm",
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "evidence_kind": kind,
        "facts": facts or [],
        "excerpt_text": excerpt,
        "url": url,
        "accessed_at": "2026-12-05T01:00:00+07:00",
    }
    body.update(extra)
    response = client.post(f"/api/admin/copilot/cases/{case_id}/evidence", json=body, headers=_csrf())
    assert response.status_code == 200, response.text
    return response.json()


def _decision(
    verdict: str,
    evidence_ids: list[int],
    *,
    locator: str = "trang 1",
    check_date: str = CHECK_DATE,
    missing_items: list[str] | None = None,
    summary: str = "Tóm tắt kiểm tra",
    proposed_action: str = "Lưu hồ sơ",
    claims: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if claims is None:
        claims = (
            [{"statement": "Kết luận", "evidence_ids": evidence_ids, "locator": locator}]
            if evidence_ids
            else []
        )
    return {
        "verdict": verdict,
        "check_as_of_date": check_date,
        "claims": claims,
        "missing_items": missing_items or [],
        "proposed_action": proposed_action,
        "summary": summary,
    }


def _approve(
    client: TestClient,
    case_id: int,
    decision: dict[str, Any],
    *,
    extra: dict[str, Any] | None = None,
) -> Any:
    body: dict[str, Any] = {"decision": decision}
    if extra:
        body.update(extra)
    return client.post(f"/api/admin/copilot/cases/{case_id}/approve", json=body, headers=_csrf())


def _count(database_url: str, table: str, where: str = "", params: tuple[object, ...] = ()) -> int:
    suffix = f" WHERE {where}" if where else ""
    return int(_scalar(database_url, f"SELECT count(*) FROM {table}{suffix}", params))


def test_from_feedback_opens_distinct_rating_and_citation_with_same_id(
    client: TestClient, test_database_url: str
) -> None:
    _make_admin(client, test_database_url)
    trace_a = _insert_trace(test_database_url)
    trace_b = _insert_trace(test_database_url)
    _insert_rating(test_database_url, trace_a, feedback_id=1)
    _insert_citation(test_database_url, trace_b, feedback_id=1)

    rating = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={
            "feedback_kind": "rating",
            "feedback_id": 1,
            "target_doc_id": DOC_WITH_TITLE,
            "check_as_of_date": CHECK_DATE,
        },
        headers=_csrf(),
    )
    assert rating.status_code == 200, rating.text
    rating_case = rating.json()
    citation = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={"feedback_kind": "citation", "feedback_id": 1, "check_as_of_date": CHECK_DATE},
        headers=_csrf(),
    )
    assert citation.status_code == 200, citation.text
    citation_case = citation.json()
    assert rating_case["id"] != citation_case["id"]
    assert rating_case["feedback_kind"] == "rating"
    assert citation_case["feedback_kind"] == "citation"
    assert citation_case["feedback_id"] == 1
    assert citation_case["target_doc_id"] == DOC_WITH_TITLE
    assert rating_case["status"] == "open"

    repeated = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={
            "feedback_kind": "rating",
            "feedback_id": 1,
            "target_doc_id": DOC_WITH_TITLE,
            "check_as_of_date": CHECK_DATE,
        },
        headers=_csrf(),
    )
    assert repeated.status_code == 200
    assert repeated.json()["id"] == rating_case["id"]
    assert _count(test_database_url, "copilot_cases") == 2
    assert _count(test_database_url, "copilot_runs") == 0
    assert _count(test_database_url, "copilot_approvals") == 0

    detail_rating = client.get(f"/api/admin/copilot/cases/{rating_case['id']}")
    assert detail_rating.status_code == 200
    payload = detail_rating.json()
    assert payload["feedback"]["kind"] == "rating"
    assert payload["feedback"]["trace_id"] == trace_a
    assert payload["feedback"]["rating"] == -1
    assert payload["feedback"]["address"] is None
    assert payload["feedback"]["trace_status"] == "answer"
    assert payload["latest_run"] is None
    detail_citation = client.get(f"/api/admin/copilot/cases/{citation_case['id']}").json()
    assert detail_citation["feedback"]["kind"] == "citation"
    assert detail_citation["feedback"]["trace_id"] == trace_b
    assert detail_citation["feedback"]["chunk_id"] == CHUNK_ID
    assert detail_citation["feedback"]["address"] is None

    listed = client.get(
        "/api/admin/copilot/cases",
        params={"source_kind": "feedback", "status": "open"},
    )
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()} == {rating_case["id"], citation_case["id"]}

    unknown = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={"feedback_kind": "rating", "feedback_id": 999},
        headers=_csrf(),
    )
    assert unknown.status_code == 404
    assert isinstance(unknown.json()["detail"], str) and unknown.json()["detail"]


def test_all_get_routes_require_admin_and_all_post_routes_require_csrf(
    client: TestClient, test_database_url: str
) -> None:
    admin_id = _make_admin(client, test_database_url)
    case_id, _trace, citation_id = _open_case_from_citation(client, test_database_url)
    client.cookies.clear()
    for url in (
        "/api/admin/copilot/cases",
        f"/api/admin/copilot/cases/{case_id}",
        "/api/admin/copilot/export.csv",
    ):
        response = client.get(url)
        assert response.status_code == 401, url

    relogin = client.post(
        "/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE}
    )
    assert relogin.status_code == 200
    excerpt = client.post(
        f"/api/admin/copilot/cases/{case_id}/excerpts",
        json={"source_field": "question", "redacted_text": "Nội dung đã che"},
        headers=_csrf(),
    )
    assert excerpt.status_code == 200
    excerpt_id = excerpt.json()["id"]
    decision = _decision("verified_no_change", [])
    posts: list[tuple[str, dict[str, Any] | None]] = [
        (
            "/api/admin/copilot/cases/from-feedback",
            {"feedback_kind": "citation", "feedback_id": citation_id},
        ),
        (f"/api/admin/copilot/cases/{case_id}/excerpts", {"source_field": "x", "redacted_text": "y"}),
        (f"/api/admin/copilot/cases/{case_id}/excerpts/{excerpt_id}/revoke", None),
        (f"/api/admin/copilot/cases/{case_id}/evidence", {"evidence_kind": "full_text", "excerpt_text": "x"}),
        (f"/api/admin/copilot/cases/{case_id}/approve", {"decision": decision}),
        (f"/api/admin/copilot/feedback/citation/{citation_id}/close", {}),
        (f"/api/admin/copilot/cases/{case_id}/close", None),
        ("/api/admin/copilot/schedule/sync", None),
    ]
    for url, body in posts:
        missing_header = client.post(url, json=body) if body is not None else client.post(url)
        assert missing_header.status_code == 403, url
        assert missing_header.json()["detail"] == "Thiếu header X-Requested-With: XMLHttpRequest"
        wrong_origin = (
            client.post(url, json=body, headers={"Origin": "http://evil.example", **_csrf()})
            if body is not None
            else client.post(url, headers={"Origin": "http://evil.example", **_csrf()})
        )
        assert wrong_origin.status_code == 403, url
    assert _count(test_database_url, "copilot_cases") == 1
    assert _count(test_database_url, "copilot_approvals") == 0
    assert _count(test_database_url, "copilot_feedback_resolutions") == 0
    assert _count(test_database_url, "copilot_runs") == 0

    _execute(test_database_url, "UPDATE accounts SET role = 'user' WHERE id = %s", (admin_id,))
    assert client.get("/api/admin/copilot/cases").status_code == 403


def test_manual_evidence_records_provenance_and_never_auto_approves(
    client: TestClient, test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_id = _make_admin(client, test_database_url)
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    evidence = _add_evidence(
        client,
        case_id,
        kind="full_text",
        facts=[_manual_fact(locator="trang 2", history_through=CHECK_DATE)],
        excerpt="Toàn văn chưa đủ căn cứ",
    )
    assert evidence["source_origin"] == "admin_manual"
    assert evidence["case_id"] == case_id
    assert evidence["facts"][0]["origin"] == "admin"
    assert evidence["facts"][0]["confirmed_by_account_id"] == admin_id
    assert evidence["facts"][0]["confirmed_at"] is not None
    assert evidence["pinned_for_approval"] is False
    detail = client.get(f"/api/admin/copilot/cases/{case_id}").json()
    assert detail["case"]["status"] == "open"
    assert detail["approvals"] == []
    assert _count(test_database_url, "copilot_approvals") == 0

    monkeypatch.setattr(client.app.state.settings, "copilot_evidence_dir", tmp_path / "evidence")
    raw = b"van ban goc dang tai len"
    uploaded = _add_evidence(
        client,
        case_id,
        kind="effectivity_history",
        excerpt=None,
        url=None,
        filename="vanban.txt",
        content_base64=base64.b64encode(raw).decode(),
        facts=[_manual_fact(locator="muc lich su", history_through=CHECK_DATE)],
    )
    expected_sha = hashlib.sha256(raw).hexdigest()
    oversized = client.post(
        f"/api/admin/copilot/cases/{case_id}/evidence",
        json={"filename": "test.pdf", "evidence_kind": "full_text", "content_base64": "A" * 13981016},
        headers=_csrf(),
    )
    assert oversized.status_code == 422
    assert uploaded["sha256"] == expected_sha
    assert uploaded["byte_length"] == len(raw)
    assert uploaded["storage_relpath"] == f"{expected_sha}.txt"
    stored = tmp_path / "evidence" / f"{expected_sha}.txt"
    assert stored.read_bytes() == raw


def test_approval_returns_422_with_detail_string_and_all_reasons_without_writing(
    client: TestClient, test_database_url: str
) -> None:
    admin_id = _make_admin(client, test_database_url)
    assert admin_id > 0
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    evidence = _add_evidence(
        client,
        case_id,
        kind="full_text",
        facts=[_manual_fact(locator="trang 1", history_through=CHECK_DATE)],
    )
    response = _approve(client, case_id, _decision("verified_no_change", [evidence["id"]]))
    assert response.status_code == 422
    payload = response.json()
    assert set(payload) == {"detail", "policy_violations"}
    assert isinstance(payload["detail"], str) and payload["detail"].strip()
    assert "lịch sử" in payload["detail"]
    assert payload["policy_violations"] == ["missing_effectivity_history"]
    assert _count(test_database_url, "copilot_approvals") == 0
    assert _sql_case_status(test_database_url, case_id) == "open"

    wrong_scope = _add_evidence(
        client,
        case_id,
        kind="full_text",
        facts=[_manual_fact(doc_id="100/2019/NĐ-CP", locator="trang 1", history_through=CHECK_DATE)],
    )
    multi = _approve(client, case_id, _decision("verified_no_change", [wrong_scope["id"]]))
    assert multi.status_code == 422
    multi_payload = multi.json()
    assert isinstance(multi_payload["detail"], str) and multi_payload["detail"].strip()
    assert "scope_mismatch" in multi_payload["policy_violations"]
    assert "missing_effectivity_history" in multi_payload["policy_violations"]
    assert len(multi_payload["policy_violations"]) >= 2
    assert _count(test_database_url, "copilot_approvals") == 0

    case_future, _trace2, _feedback2 = _open_case_from_citation(client, test_database_url)
    future_evidence = _add_evidence(
        client,
        case_future,
        kind="amending_act",
        facts=[
            _manual_fact(
                locator="dieu 1",
                effect="amended",
                effective_on="2027-01-01",
            )
        ],
    )
    future = _approve(
        client,
        case_future,
        _decision("verified_changed", [future_evidence["id"]], locator="dieu 1"),
    )
    assert future.status_code == 422
    assert "effective_date_after_check" in future.json()["policy_violations"]
    assert "missing_change_evidence" in future.json()["policy_violations"]
    assert _count(test_database_url, "copilot_approvals") == 0


def _sql_case_status(database_url: str, case_id: int) -> str:
    return str(_scalar(database_url, "SELECT status FROM copilot_cases WHERE id = %s", (case_id,)))


def test_manual_approval_accepts_all_four_change_kinds_and_records_manual_without_run(
    client: TestClient, test_database_url: str
) -> None:
    admin_id = _make_admin(client, test_database_url)
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    evidence_ids = []
    for index, kind in enumerate(("amending_act", "repealing_act", "consolidated_act", "official_gazette"), 1):
        item = _add_evidence(
            client,
            case_id,
            kind=kind,
            facts=[
                _manual_fact(
                    locator=f"vi tri {index}",
                    effect="amended",
                    effective_on="2026-12-01",
                )
            ],
        )
        evidence_ids.append(item["id"])
    decision = _decision(
        "verified_changed",
        evidence_ids,
        claims=[
            {"statement": f"Nhận định {index}", "evidence_ids": [evidence_id], "locator": f"vi tri {index}"}
            for index, evidence_id in enumerate(evidence_ids, 1)
        ],
    )
    response = _approve(client, case_id, decision)
    assert response.status_code == 200, response.text
    approval = response.json()
    assert approval["approval_mode"] == "manual"
    assert approval["run_id"] is None
    assert approval["supersedes_approval_id"] is None
    assert approval["decision"]["verdict"] == "verified_changed"
    assert approval["evidence_ids"] == sorted(evidence_ids)
    assert approval["approved_by_account_id"] == admin_id
    assert _sql_case_status(test_database_url, case_id) == "approved"
    assert _count(test_database_url, "copilot_approvals") == 1
    assert _count(test_database_url, "copilot_approval_evidences") == 4
    pinned = _rows(
        test_database_url,
        "SELECT id, pinned_for_approval FROM copilot_evidences WHERE case_id = %s ORDER BY id",
        (case_id,),
    )
    assert all(bool(row[1]) for row in pinned)
    final_decision = _scalar(
        test_database_url, "SELECT final_decision_json FROM copilot_approvals WHERE id = %s", (approval["id"],)
    )
    assert final_decision["verdict"] == "verified_changed"
    assert final_decision["conflict_resolutions"] == []
    assert len(final_decision["used_facts"]) == 4


def test_rating_approval_rejects_legal_verdict_and_allows_triage_only(
    client: TestClient, test_database_url: str
) -> None:
    _make_admin(client, test_database_url)
    trace_id = _insert_trace(test_database_url)
    rating_id = _insert_rating(test_database_url, trace_id)
    opened = client.post(
        "/api/admin/copilot/cases/from-feedback",
        json={"feedback_kind": "rating", "feedback_id": rating_id},
        headers=_csrf(),
    )
    assert opened.status_code == 200
    case_id = int(opened.json()["id"])
    evidence = _add_evidence(
        client,
        case_id,
        kind="effectivity_history",
        facts=[_manual_fact(locator="trang 1", history_through=CHECK_DATE)],
    )
    rejected = _approve(client, case_id, _decision("verified_no_change", [evidence["id"]]))
    assert rejected.status_code == 422
    assert "rating_requires_triage_only" in rejected.json()["policy_violations"]
    assert _count(test_database_url, "copilot_approvals") == 0

    triage = _decision("triage_only", [], claims=[])
    accepted = _approve(client, case_id, triage)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["decision"]["verdict"] == "triage_only"
    assert accepted.json()["evidence_ids"] == []


def test_conflict_resolution_unlocks_only_with_grounded_case_evidence(
    client: TestClient, test_database_url: str
) -> None:
    _make_admin(client, test_database_url)
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    unchanged = _add_evidence(
        client,
        case_id,
        kind="metadata_property",
        facts=[_manual_fact(locator="thuoc tinh", history_through=CHECK_DATE)],
    )
    amendment = _add_evidence(
        client,
        case_id,
        kind="amending_act",
        facts=[_manual_fact(locator="sua doi", effect="amended", effective_on="2026-12-01")],
    )
    resolving = _add_evidence(
        client,
        case_id,
        kind="official_gazette",
        facts=[_manual_fact(locator="cong bao", effect="repealed", effective_on="2026-12-02")],
    )
    decision = _decision("verified_changed", [amendment["id"]], locator="sua doi")
    blocked = _approve(client, case_id, decision)
    assert blocked.status_code == 422
    assert "unresolved_conflict" in blocked.json()["policy_violations"]

    weak = _add_evidence(
        client,
        case_id,
        kind="full_text",
        facts=[_manual_fact(locator="toan van", effect="amended", effective_on="2027-01-01")],
    )
    weak_resolution = _approve(
        client,
        case_id,
        decision,
        extra={
            "conflict_resolutions": [
                {
                    "conflicting_evidence_ids": [unchanged["id"], amendment["id"]],
                    "resolving_evidence_ids": [weak["id"]],
                    "reason": "Đã đánh dấu đã giải quyết",
                }
            ]
        },
    )
    assert weak_resolution.status_code == 422
    assert "invalid_conflict_resolution" in weak_resolution.json()["policy_violations"]
    assert "unresolved_conflict" in weak_resolution.json()["policy_violations"]
    assert _count(test_database_url, "copilot_approvals") == 0

    grounded = _approve(
        client,
        case_id,
        decision,
        extra={
            "conflict_resolutions": [
                {
                    "conflicting_evidence_ids": [unchanged["id"], amendment["id"]],
                    "resolving_evidence_ids": [resolving["id"]],
                    "reason": "Công báo xác định thay đổi có hiệu lực từ 02/12/2026",
                }
            ]
        },
    )
    assert grounded.status_code == 200, grounded.text
    approval = grounded.json()
    assert approval["conflict_resolutions"][0]["reason"].startswith("Công báo")
    assert set(approval["evidence_ids"]) == {unchanged["id"], amendment["id"], resolving["id"]}
    assert _count(test_database_url, "copilot_approvals") == 1
    assert _count(test_database_url, "copilot_approval_evidences") == 3
    stored = _scalar(
        test_database_url, "SELECT final_decision_json FROM copilot_approvals WHERE id = %s", (approval["id"],)
    )
    assert stored["conflict_resolutions"][0]["resolving_evidence_ids"] == [resolving["id"]]
    detail = client.get(f"/api/admin/copilot/cases/{case_id}").json()
    assert {item["id"] for item in detail["evidences"]} >= {
        unchanged["id"],
        amendment["id"],
        resolving["id"],
    }
    assert detail["approvals"][-1]["conflict_resolutions"][0]["reason"].startswith("Công báo")


def test_excerpts_approve_revoke_cycle_and_unknown_excerpt(
    client: TestClient, test_database_url: str
) -> None:
    admin_id = _make_admin(client, test_database_url)
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    created = client.post(
        f"/api/admin/copilot/cases/{case_id}/excerpts",
        json={"source_field": "note", "redacted_text": "Người dân phản ánh [đã che]"},
        headers=_csrf(),
    )
    assert created.status_code == 200
    excerpt = created.json()
    assert excerpt["approved_by_account_id"] == admin_id
    assert excerpt["revoked_at"] is None
    detail = client.get(f"/api/admin/copilot/cases/{case_id}").json()
    assert len(detail["excerpts"]) == 1
    revoked = client.post(
        f"/api/admin/copilot/cases/{case_id}/excerpts/{excerpt['id']}/revoke",
        headers=_csrf(),
    )
    assert revoked.status_code == 200
    assert revoked.json()["revoked_at"] is not None
    again = client.post(
        f"/api/admin/copilot/cases/{case_id}/excerpts/{excerpt['id']}/revoke",
        headers=_csrf(),
    )
    assert again.status_code == 200
    assert again.json()["revoked_at"] == revoked.json()["revoked_at"]
    assert client.get(f"/api/admin/copilot/cases/{case_id}").json()["excerpts"][0]["revoked_at"] is not None
    missing = client.post(
        f"/api/admin/copilot/cases/{case_id}/excerpts/999999/revoke", headers=_csrf()
    )
    assert missing.status_code == 404


def test_manual_approve_correction_close_feedback_and_close_case_are_independent(
    client: TestClient, test_database_url: str
) -> None:
    admin_id = _make_admin(client, test_database_url)
    case_id, trace_id, citation_id = _open_case_from_citation(client, test_database_url)
    evidence = _add_evidence(
        client,
        case_id,
        kind="effectivity_history",
        facts=[_manual_fact(locator="trang 1", history_through=CHECK_DATE)],
    )
    first = _approve(client, case_id, _decision("verified_no_change", [evidence["id"]]))
    assert first.status_code == 200, first.text
    first_approval = first.json()
    original_row = _rows(
        test_database_url,
        "SELECT id, decision, final_decision_json, approved_at FROM copilot_approvals WHERE id = %s",
        (first_approval["id"],),
    )[0]

    corrected = _approve(
        client,
        case_id,
        _decision(
            "verified_no_change",
            [evidence["id"]],
            summary="Bản đính chính",
            proposed_action="Đính chính phiếu",
        ),
        extra={"supersedes_approval_id": first_approval["id"]},
    )
    assert corrected.status_code == 200, corrected.text
    second_approval = corrected.json()
    assert second_approval["id"] != first_approval["id"]
    assert second_approval["supersedes_approval_id"] == first_approval["id"]
    assert second_approval["decision"]["summary"] == "Bản đính chính"
    assert (
        _rows(
            test_database_url,
            "SELECT id, decision, final_decision_json, approved_at FROM copilot_approvals WHERE id = %s",
            (first_approval["id"],),
        )[0]
        == original_row
    )
    assert _count(test_database_url, "copilot_approvals") == 2
    detail = client.get(f"/api/admin/copilot/cases/{case_id}").json()
    assert [item["id"] for item in detail["approvals"]] == [first_approval["id"], second_approval["id"]]

    missing_supersede = _approve(
        client,
        case_id,
        _decision("verified_no_change", [evidence["id"]]),
        extra={"supersedes_approval_id": 999999},
    )
    assert missing_supersede.status_code == 404
    assert _count(test_database_url, "copilot_approvals") == 2

    other_case, _t2, _f2 = _open_case_from_citation(client, test_database_url)
    other_evidence = _add_evidence(
        client,
        other_case,
        kind="effectivity_history",
        facts=[_manual_fact(locator="trang 1", history_through=CHECK_DATE)],
    )
    other_approval = _approve(client, other_case, _decision("verified_no_change", [other_evidence["id"]]))
    assert other_approval.status_code == 200
    wrong_case = _approve(
        client,
        case_id,
        _decision("verified_no_change", [evidence["id"]]),
        extra={"supersedes_approval_id": other_approval.json()["id"]},
    )
    assert wrong_case.status_code == 422

    feedback_before = _rows(test_database_url, "SELECT * FROM feedback ORDER BY id")
    citation_before = _rows(test_database_url, "SELECT * FROM citation_reports ORDER BY id")
    traces_before = _rows(test_database_url, "SELECT * FROM traces ORDER BY id")
    closed_feedback = client.post(
        f"/api/admin/copilot/feedback/citation/{citation_id}/close",
        json={"resolution_note": "Đã đối chiếu nguồn", "linked_case_id": case_id},
        headers=_csrf(),
    )
    assert closed_feedback.status_code == 200, closed_feedback.text
    resolution = closed_feedback.json()
    assert resolution["feedback_kind"] == "citation"
    assert resolution["feedback_id"] == citation_id
    assert resolution["resolved_by_account_id"] == admin_id
    assert resolution["linked_case_id"] == case_id
    repeat_close = client.post(
        f"/api/admin/copilot/feedback/citation/{citation_id}/close",
        json={"resolution_note": "ghi đè"},
        headers=_csrf(),
    )
    assert repeat_close.status_code == 200
    assert repeat_close.json()["resolved_at"] == resolution["resolved_at"]
    assert repeat_close.json()["resolution_note"] == "Đã đối chiếu nguồn"
    assert _rows(test_database_url, "SELECT * FROM feedback ORDER BY id") == feedback_before
    assert _rows(test_database_url, "SELECT * FROM citation_reports ORDER BY id") == citation_before
    assert _rows(test_database_url, "SELECT * FROM traces ORDER BY id") == traces_before
    assert _sql_case_status(test_database_url, case_id) == "approved"
    assert _count(test_database_url, "copilot_approvals") == 3

    closed_case = client.post(f"/api/admin/copilot/cases/{case_id}/close", headers=_csrf())
    assert closed_case.status_code == 200, closed_case.text
    payload = closed_case.json()
    assert payload["status"] == "closed"
    assert payload["closed_at"] is not None
    assert payload["closed_by_account_id"] == admin_id
    closed_at_first = payload["closed_at"]
    repeat_case_close = client.post(f"/api/admin/copilot/cases/{case_id}/close", headers=_csrf())
    assert repeat_case_close.status_code == 200
    assert repeat_case_close.json()["closed_at"] == closed_at_first
    assert _count(test_database_url, "copilot_approvals") == 3
    assert _count(test_database_url, "copilot_feedback_resolutions") == 1
    assert _rows(test_database_url, "SELECT * FROM feedback ORDER BY id") == feedback_before
    assert _rows(test_database_url, "SELECT * FROM traces ORDER BY id") == traces_before
    assert client.get(f"/api/admin/copilot/cases/{case_id}").json()["feedback_resolution"]["feedback_id"] == citation_id
    assert trace_id > 0

    after_close = client.post(
        f"/api/admin/copilot/cases/{case_id}/evidence",
        json={"evidence_kind": "full_text", "excerpt_text": "x"},
        headers=_csrf(),
    )
    assert after_close.status_code == 409
    assert "đã đóng" in after_close.json()["detail"]



def test_case_detail_includes_latest_run_safe_fields_without_raw_state_or_private_text(
    client: TestClient, test_database_url: str
) -> None:
    _make_admin(client, test_database_url)
    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    assert client.get(f"/api/admin/copilot/cases/{case_id}").json()["latest_run"] is None

    older_id = _insert_run(
        test_database_url,
        case_id,
        status="stopped",
        step_count=1,
        draft_json={"verdict": "unverified", "summary": "bản cũ", "prompt": "SECRET_OLD_PROMPT"},
    )
    assert older_id > 0
    cancel_at = datetime(2026, 12, 5, 9, 30, tzinfo=UTC)
    latest_id = _insert_run(
        test_database_url,
        case_id,
        engine_mode="agent",
        status="paused_restart",
        step_count=4,
        tool_call_count=2,
        cost_usd="0.125000",
        cost_unknown=True,
        last_call_uncertain=True,
        cancel_requested_at=cancel_at,
        state_json={
            "excerpt_ids": [9],
            "prompt": "SECRET_STATE_PROMPT",
            "excerpt_text": "SECRET_STATE_PRIVATE",
            "messages": [{"role": "user", "content": "SECRET_CHAT"}],
        },
        draft_json={
            "verdict": "verified_changed",
            "check_as_of_date": "2026-12-06",
            "summary": "Bản nháp cần duyệt",
            "proposed_action": "Bổ sung Công báo",
            "claims": [
                {
                    "statement": "Điều 6 đã sửa đổi",
                    "evidence_ids": [1, 2],
                    "locator": "trang 3",
                    "prompt": "SECRET_CLAIM_PROMPT",
                    "raw_excerpt": "SECRET_CLAIM_PRIVATE",
                },
                {
                    "statement": "bad ids ignored",
                    "evidence_ids": [True, "3", 4],
                    "locator": None,
                    "extra": "SECRET_CLAIM_EXTRA",
                },
            ],
            "missing_items": ["Thiếu lịch sử", "", 123],
            "policy_violations": ["missing_effectivity_history", 1, " "],
            "prompt": "SECRET_DRAFT_PROMPT",
            "raw_state": "SECRET_RAW_STATE",
            "private_text": "SECRET_PRIVATE_TEXT",
            "approved": True,
        },
    )
    assert latest_id > older_id

    response = client.get(f"/api/admin/copilot/cases/{case_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    run = body["latest_run"]
    assert run["id"] == latest_id
    assert run["case_id"] == case_id
    assert run["engine_mode"] == "agent"
    assert run["status"] == "paused_restart"
    assert run["step_count"] == 4
    assert run["tool_call_count"] == 2
    assert run["cost_usd"] == 0.125
    assert run["cost_unknown"] is True
    assert run["last_call_uncertain"] is True
    assert datetime.fromisoformat(run["cancel_requested_at"].replace("Z", "+00:00")) == cancel_at
    assert set(run) == {
        "id",
        "case_id",
        "engine_mode",
        "status",
        "step_count",
        "tool_call_count",
        "cost_usd",
        "cost_unknown",
        "last_call_uncertain",
        "cancel_requested_at",
        "draft",
    }
    assert run["draft"] == {
        "verdict": "verified_changed",
        "check_as_of_date": "2026-12-06",
        "claims": [
            {"statement": "Điều 6 đã sửa đổi", "evidence_ids": [1, 2], "locator": "trang 3"},
            {"statement": "bad ids ignored", "evidence_ids": [4], "locator": ""},
        ],
        "missing_items": ["Thiếu lịch sử"],
        "proposed_action": "Bổ sung Công báo",
        "summary": "Bản nháp cần duyệt",
        "policy_violations": ["missing_effectivity_history"],
    }
    serialized = json.dumps(body, ensure_ascii=False)
    for forbidden in (
        "state_json",
        "SECRET_STATE_PROMPT",
        "SECRET_STATE_PRIVATE",
        "SECRET_CHAT",
        "SECRET_CLAIM_PROMPT",
        "SECRET_CLAIM_PRIVATE",
        "SECRET_DRAFT_PROMPT",
        "SECRET_RAW_STATE",
        "SECRET_PRIVATE_TEXT",
        "SECRET_OLD_PROMPT",
    ):
        assert forbidden not in serialized

    other_case, _trace2, _feedback2 = _open_case_from_citation(client, test_database_url)
    other_run_id = _insert_run(
        test_database_url,
        other_case,
        engine_mode="workflow",
        status="running",
        step_count=0,
        cost_usd="0.010000",
        cost_unknown=False,
        last_call_uncertain=False,
        state_json={"prompt": "SECRET_OTHER_STATE"},
        draft_json={"verdict": "unverified", "summary": "hồ sơ khác"},
    )
    other = client.get(f"/api/admin/copilot/cases/{other_case}").json()["latest_run"]
    assert other["id"] == other_run_id
    assert other["status"] == "running"
    assert other["engine_mode"] == "workflow"
    assert other["draft"]["summary"] == "hồ sơ khác"
    assert client.get(f"/api/admin/copilot/cases/{case_id}").json()["latest_run"]["id"] == latest_id

def test_schedule_sync_is_idempotent_catches_up_and_export_csv_matches_db(
    client: TestClient, test_database_url: str, fake_clock: FakeClock
) -> None:
    _make_admin(client, test_database_url)
    first = client.post("/api/admin/copilot/schedule/sync", headers=_csrf())
    assert first.status_code == 200, first.text
    first_payload = first.json()
    assert first_payload["created"] > 0
    assert first_payload["total_cases"] == first_payload["created"]
    prefixes = {"weekly-", "monthly-", "quarterly-", "effectivity-"}
    assert all(any(key.startswith(prefix) for key in first_payload["created_keys"]) for prefix in prefixes)
    db_cases = _count(test_database_url, "copilot_cases")
    distinct_keys = int(_scalar(test_database_url, "SELECT count(DISTINCT schedule_key) FROM copilot_cases"))
    assert db_cases == first_payload["total_cases"] == distinct_keys
    assert _count(test_database_url, "copilot_runs") == 0

    second = client.post("/api/admin/copilot/schedule/sync", headers=_csrf())
    assert second.status_code == 200
    assert second.json()["created"] == 0
    assert second.json()["total_cases"] == first_payload["total_cases"]
    assert _count(test_database_url, "copilot_cases") == db_cases
    assert _count(test_database_url, "copilot_runs") == 0

    fake_clock.set(datetime(2026, 12, 14, 9, 0, tzinfo=UTC))
    relogin = client.post(
        "/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE}
    )
    assert relogin.status_code == 200, relogin.text
    caught_up = client.post("/api/admin/copilot/schedule/sync", headers=_csrf())
    assert caught_up.status_code == 200
    catch_payload = caught_up.json()
    assert catch_payload["created"] > 0
    assert catch_payload["overdue"] >= 1
    done = client.post("/api/admin/copilot/schedule/sync", headers=_csrf())
    assert done.status_code == 200
    assert done.json()["created"] == 0
    assert _count(test_database_url, "copilot_cases") == db_cases + catch_payload["created"]
    assert _count(test_database_url, "copilot_runs") == 0
    assert int(_scalar(test_database_url, "SELECT count(DISTINCT schedule_key) FROM copilot_cases")) == _count(
        test_database_url, "copilot_cases"
    )

    case_id, _trace, _feedback = _open_case_from_citation(client, test_database_url)
    evidence = _add_evidence(
        client,
        case_id,
        kind="effectivity_history",
        facts=[_manual_fact(locator="trang 1", history_through=CHECK_DATE)],
        url="https://congbao.chinhphu.vn/van-ban/168.htm",
    )
    approval = _approve(client, case_id, _decision("verified_no_change", [evidence["id"]]))
    assert approval.status_code == 200, approval.text
    approvals_before = _rows(test_database_url, "SELECT * FROM copilot_approvals ORDER BY id")
    cases_before = _count(test_database_url, "copilot_cases")
    export = client.get("/api/admin/copilot/export.csv")
    assert export.status_code == 200, export.text
    assert export.headers["content-type"].startswith("text/csv")
    assert "attachment" in export.headers["content-disposition"]
    reader = csv.DictReader(io.StringIO(export.text))
    assert reader.fieldnames == EXPECTED_CSV_FIELDS
    rows = list(reader)
    assert len(rows) == cases_before
    row_by_doc = {row["doc_id"]: row for row in rows if row["doc_id"] == DOC_WITH_TITLE and row["approved_by"]}
    assert row_by_doc
    target_row = row_by_doc[DOC_WITH_TITLE]
    assert target_row["checked_on"] == CHECK_DATE
    assert target_row["observed_status"] == "verified_no_change"
    assert target_row["approved_by"] == ADMIN_EMAIL
    assert target_row["approved_on"]
    assert target_row["source_url"] == "https://congbao.chinhphu.vn/van-ban/168.htm"
    assert target_row["snapshot_status"]
    assert target_row["action"] == "Lưu hồ sơ"
    assert _rows(test_database_url, "SELECT * FROM copilot_approvals ORDER BY id") == approvals_before
    assert _count(test_database_url, "copilot_cases") == cases_before
    assert _count(test_database_url, "copilot_runs") == 0


def test_schedule_catches_up_month_and_quarter_after_clock_gap(test_database_url: str, tmp_path: Path) -> None:
    corpus_dir = tmp_path / "corpus"
    (corpus_dir / "data").mkdir(parents=True)
    (corpus_dir / "provenance").mkdir(parents=True)
    (corpus_dir / "data" / "documents.jsonl").write_text(
        json.dumps({"doc_id": DOC_WITH_TITLE, "index": True, "loaded": False}) + "\n",
        encoding="utf-8",
    )
    (corpus_dir / "provenance" / "effectivity_future.toml").write_text(
        '[[rows]]\nprovision_id = "236/2026/NĐ-CP:Điều18.Khoản2"\n'
        'effective_from = "2027-07-01"\nsource_doc = "218/2026/NĐ-CP"\n',
        encoding="utf-8",
    )

    async def scenario(pool):
        first = await sync_schedule(pool, corpus_dir=corpus_dir, now=datetime(2026, 12, 6, 9, 0, tzinfo=UTC))
        assert first.created == 4
        assert _scalar(test_database_url, "SELECT target_doc_id FROM copilot_cases "
                       "WHERE schedule_key LIKE 'effectivity-%%'") == "236/2026/NĐ-CP"
        assert first.created_keys == [
            "weekly-2026-11-30:" + DOC_WITH_TITLE,
            "monthly-2026-12:" + DOC_WITH_TITLE,
            "quarterly-2026-Q4:" + DOC_WITH_TITLE,
            "effectivity-2027-07-01-236/2026/NĐ-CP:Điều18.Khoản2",
        ]
        again = await sync_schedule(pool, corpus_dir=corpus_dir, now=datetime(2026, 12, 6, 9, 0, tzinfo=UTC))
        assert again.created == 0
        later = await sync_schedule(pool, corpus_dir=corpus_dir, now=datetime(2027, 1, 4, 9, 0, tzinfo=UTC))
        assert later.created > 0
        assert "weekly-2026-12-07:" + DOC_WITH_TITLE in later.created_keys
        assert "weekly-2026-12-14:" + DOC_WITH_TITLE in later.created_keys
        assert "monthly-2027-01:" + DOC_WITH_TITLE in later.created_keys
        assert "quarterly-2027-Q1:" + DOC_WITH_TITLE in later.created_keys
        assert later.overdue >= 1
        third = await sync_schedule(pool, corpus_dir=corpus_dir, now=datetime(2027, 1, 4, 9, 0, tzinfo=UTC))
        assert third.created == 0

    run_with_pool(test_database_url, scenario)
    assert _count(test_database_url, "copilot_runs") == 0
