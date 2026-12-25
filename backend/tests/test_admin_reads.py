"""Hợp đồng đọc vận hành `/api/admin/{traces,feedback,usage}` (P5-03, spec §2.3)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from tests.support import FakeClock

ADMIN_EMAIL = "quantri@example.com"
PASSWORD_VALUE = "matkhau123"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Router admin đã wire trong `create_app` (ticket 06).
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client


def _execute(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(query, params)


def _scalar(test_database_url: str, query: str, params: tuple[object, ...] = ()):
    with psycopg.connect(test_database_url) as conn:
        return conn.execute(query, params).fetchone()[0]


def _account_id(test_database_url: str, email: str) -> int:
    return int(_scalar(test_database_url, "SELECT id FROM accounts WHERE email = %s", (email,)))


def _make_admin(client: TestClient, test_database_url: str) -> None:
    response = client.post("/api/auth/register", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    _execute(test_database_url, "UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
    client.cookies.clear()
    login = client.post("/api/admin/session", json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert login.status_code == 200, login.text


def _direct_account(test_database_url: str, email: str, *, locked: bool = False) -> int:
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(
            "INSERT INTO accounts (email, password_hash, locked) VALUES (%s, 'x', %s) RETURNING id",
            (email, locked),
        ).fetchone()
    return int(row[0])


def _trace(
    test_database_url: str,
    *,
    created_at: datetime,
    status: str = "answer",
    account_id: int | None = None,
    question: str | None = "câu hỏi?",
    intent: str | None = "hoi_phap_luat",
    degraded: bool = False,
    cost_usd: float = 0.0,
    latency_ms: int = 100,
    detail: dict[str, Any] | None = None,
    client_ip_hash: str | None = "v1:bi-mat",
) -> int:
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO traces (account_id, client_ip_hash, question, status, intent, degraded,
                                cost_usd, latency_ms, detail, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                account_id,
                client_ip_hash,
                question,
                status,
                intent,
                degraded,
                Decimal(str(cost_usd)),
                latency_ms,
                Jsonb(detail or {}),
                created_at,
            ),
        ).fetchone()
    return int(row[0])


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_reads_require_admin_session(client: TestClient, test_database_url: str) -> None:
    for url in ("/api/admin/traces", "/api/admin/traces/1", "/api/admin/feedback", "/api/admin/usage"):
        response = client.get(url)
        assert response.status_code == 401, url
        assert response.json()["detail"] == "Chưa đăng nhập"


def test_reads_reject_demoted_admin_with_403(client: TestClient, test_database_url: str) -> None:
    _make_admin(client, test_database_url)
    assert client.get("/api/admin/traces").status_code == 200

    _execute(test_database_url, "UPDATE accounts SET role = 'user' WHERE email = %s", (ADMIN_EMAIL,))
    for url in ("/api/admin/traces", "/api/admin/feedback", "/api/admin/usage"):
        response = client.get(url)
        assert response.status_code == 403, url
        assert response.json()["detail"] == "Chỉ admin được truy cập"


def test_traces_list_filter_pagination_clamp_and_shapes(
    client: TestClient, test_database_url: str, fake_clock: FakeClock
) -> None:
    _make_admin(client, test_database_url)
    now = fake_clock.now()
    admin_id = _account_id(test_database_url, ADMIN_EMAIL)
    oldest = _trace(
        test_database_url, created_at=now - timedelta(minutes=3), status="answer", account_id=admin_id, cost_usd=0.001
    )
    middle = _trace(
        test_database_url,
        created_at=now - timedelta(minutes=2),
        status="refusal",
        question=None,
        intent=None,
        degraded=True,
        cost_usd=0.002,
        latency_ms=250,
    )
    newest = _trace(
        test_database_url,
        created_at=now - timedelta(minutes=1),
        status="answer_warning",
        account_id=None,
        question="Mức phạt nồng độ cồn?",
        cost_usd=0.0125,
        latency_ms=1500,
    )

    all_rows = client.get("/api/admin/traces")
    assert all_rows.status_code == 200, all_rows.text
    body = all_rows.json()
    assert [row["id"] for row in body] == [newest, middle, oldest]
    assert body[0]["cau_hoi"] == "Mức phạt nồng độ cồn?"
    assert body[0]["account_id"] is None
    assert body[0]["cost_usd"] == pytest.approx(0.0125)
    assert isinstance(body[0]["cost_usd"], float)
    assert body[0]["latency_ms"] == 1500
    assert body[1]["cau_hoi"] is None
    assert body[1]["degraded"] is True
    expected_keys = {
        "id",
        "created_at",
        "account_id",
        "status",
        "intent",
        "degraded",
        "cost_usd",
        "latency_ms",
        "cau_hoi",
    }
    for row in body:
        assert set(row) == expected_keys
    assert "client_ip_hash" not in all_rows.text

    filtered = client.get("/api/admin/traces", params={"status": "answer"})
    assert [row["id"] for row in filtered.json()] == [oldest]
    refused = client.get("/api/admin/traces", params={"status": "refusal"})
    assert [row["id"] for row in refused.json()] == [middle]

    page = client.get("/api/admin/traces", params={"limit": 2, "offset": 1})
    assert [row["id"] for row in page.json()] == [middle, oldest]
    clamped_low = client.get("/api/admin/traces", params={"limit": 0, "offset": -5})
    assert [row["id"] for row in clamped_low.json()] == [newest]
    clamped_high = client.get("/api/admin/traces", params={"limit": 999})
    assert len(clamped_high.json()) == 3

    invalid = client.get("/api/admin/traces", params={"status": "rac"})
    assert invalid.status_code == 400
    assert isinstance(invalid.json()["detail"], str)


def test_trace_detail_returns_raw_detail_and_404(
    client: TestClient, test_database_url: str, fake_clock: FakeClock
) -> None:
    _make_admin(client, test_database_url)
    detail = {
        "analyzer": {"usage": {"prompt_tokens": 10}},
        "chi_phi": {"cost_unknown": True},
        "generations": [{"usage": {"completion_tokens": 3}}],
    }
    trace_id = _trace(
        test_database_url,
        created_at=fake_clock.now(),
        status="answer_warning",
        cost_usd=0.0042,
        latency_ms=321,
        detail=detail,
    )

    response = client.get(f"/api/admin/traces/{trace_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id", "created_at", "status", "cost_usd", "latency_ms", "detail"}
    assert body["id"] == trace_id
    assert body["status"] == "answer_warning"
    assert body["cost_usd"] == pytest.approx(0.0042)
    assert body["latency_ms"] == 321
    assert body["detail"] == detail

    missing = client.get("/api/admin/traces/999999")
    assert missing.status_code == 404
    assert isinstance(missing.json()["detail"], str)


def test_feedback_unions_rating_and_citation_with_trace_context(
    client: TestClient, test_database_url: str, fake_clock: FakeClock
) -> None:
    _make_admin(client, test_database_url)
    now = fake_clock.now()
    rating_trace = _trace(
        test_database_url, created_at=now - timedelta(hours=2), status="answer", question="Câu hỏi đánh giá?"
    )
    citation_trace = _trace(
        test_database_url,
        created_at=now - timedelta(hours=1),
        status="answer_warning",
        intent="hoi_phap_luat",
        question="Câu hỏi trích dẫn?",
    )
    purged_trace = _trace(test_database_url, created_at=now - timedelta(minutes=30), question=None)
    _execute(
        test_database_url,
        "INSERT INTO feedback (trace_id, rating, note, created_at) VALUES (%s, %s, %s, %s)",
        (rating_trace, 1, "Hữu ích", now - timedelta(minutes=10)),
    )
    _execute(
        test_database_url,
        """
        INSERT INTO citation_reports (trace_id, chunk_id, reason, note, created_at)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (citation_trace, "chunk-1", "sai_so_hieu", "Sai số hiệu", now - timedelta(minutes=5)),
    )
    _execute(
        test_database_url,
        "INSERT INTO feedback (trace_id, rating, note, created_at) VALUES (%s, %s, %s, %s)",
        (purged_trace, -1, None, now - timedelta(minutes=1)),
    )

    response = client.get("/api/admin/feedback")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["kind"] for row in body] == ["rating", "citation", "rating"]

    newest, citation, oldest = body
    assert newest["rating"] == -1
    assert newest["chunk_id"] is None and newest["reason"] is None
    assert newest["cau_hoi"] is None
    assert newest["address"] is None

    assert citation["trace_id"] == citation_trace
    assert citation["rating"] is None
    assert citation["chunk_id"] == "chunk-1"
    assert citation["reason"] == "sai_so_hieu"
    assert citation["note"] == "Sai số hiệu"
    assert citation["address"] is None
    assert citation["status"] == "answer_warning"
    assert citation["cau_hoi"] == "Câu hỏi trích dẫn?"

    assert oldest["rating"] == 1
    assert oldest["cau_hoi"] == "Câu hỏi đánh giá?"
    expected_keys = {
        "id",
        "trace_id",
        "kind",
        "rating",
        "note",
        "chunk_id",
        "reason",
        "address",
        "created_at",
        "status",
        "intent",
        "cau_hoi",
    }
    for row in body:
        assert set(row) == expected_keys

    page = client.get("/api/admin/feedback", params={"limit": 2, "offset": 2})
    assert [row["kind"] for row in page.json()] == ["rating"]
    assert page.json()[0]["rating"] == 1
    _execute(
        test_database_url,
        """INSERT INTO copilot_feedback_resolutions(feedback_kind, feedback_id, resolved_by_account_id)
           SELECT 'rating', %s, id FROM accounts WHERE email=%s""",
        (body[0]["id"], ADMIN_EMAIL),
    )
    feedback = "/api/admin/feedback"
    assert client.get(feedback, params={"open_only": True, "limit": 1}).json() == [body[1]]
    assert client.get(feedback, params={"kind": "rating", "feedback_id": body[2]["id"]}).json() == [body[2]]


def test_usage_covers_every_account_and_only_last_30_calendar_days(
    client: TestClient, test_database_url: str, fake_clock: FakeClock
) -> None:
    _make_admin(client, test_database_url)
    now = fake_clock.now()
    # 09:00 UTC = 16:00 ICT ngày 2026-12-06; cửa sổ 30 ngày lịch bắt đầu 2026-11-07 00:00 ICT.
    window_start = datetime(2026, 11, 6, 17, 0, tzinfo=UTC)
    assert window_start == datetime.combine(
        now.astimezone(TZ).date() - timedelta(days=29), datetime.min.time(), tzinfo=TZ
    ).astimezone(UTC)

    active_id = _direct_account(test_database_url, "active@example.com")
    idle_id = _direct_account(test_database_url, "idle@example.com")
    locked_id = _direct_account(test_database_url, "locked@example.com", locked=True)
    old_only_id = _direct_account(test_database_url, "old@example.com")

    _trace(
        test_database_url,
        created_at=window_start,
        account_id=active_id,
        status="answer",
        cost_usd=0.010,
    )
    _trace(
        test_database_url,
        created_at=window_start - timedelta(seconds=1),
        account_id=active_id,
        status="error",
        cost_usd=9.0,
    )
    latest_at = now - timedelta(minutes=1)
    _trace(
        test_database_url,
        created_at=latest_at,
        account_id=active_id,
        status="refusal",
        cost_usd=0.0025,
    )
    _trace(
        test_database_url, created_at=now - timedelta(hours=1), account_id=locked_id, status="xa_giao", cost_usd=0.001
    )
    _trace(
        test_database_url,
        created_at=now - timedelta(days=31),
        account_id=old_only_id,
        status="answer",
        cost_usd=1.0,
    )

    response = client.get("/api/admin/usage")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body[0]) == {"account_id", "email", "turns", "cost_usd", "last_active_at", "last_status"}
    by_account = {row["account_id"]: row for row in body}
    assert set(by_account) == {_account_id(test_database_url, ADMIN_EMAIL), active_id, idle_id, locked_id, old_only_id}

    active = by_account[active_id]
    assert active["email"] == "active@example.com"
    assert active["turns"] == 2
    assert active["cost_usd"] == pytest.approx(0.0125)
    assert _parse_dt(active["last_active_at"]) == latest_at
    assert active["last_status"] == "refusal"

    idle = by_account[idle_id]
    assert idle["turns"] == 0
    assert idle["cost_usd"] == 0
    assert idle["last_active_at"] is None
    assert idle["last_status"] is None

    locked = by_account[locked_id]
    assert locked["turns"] == 1
    assert locked["last_status"] == "xa_giao"

    old_only = by_account[old_only_id]
    assert old_only["turns"] == 0
    assert old_only["cost_usd"] == 0
    assert old_only["last_active_at"] is None
    assert old_only["last_status"] is None
