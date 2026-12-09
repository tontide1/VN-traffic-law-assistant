"""Hợp đồng `GET /api/admin/stats/daily` trên PostgreSQL thật (P5-05, spec §2.5)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

STATS = "/api/admin/stats/daily"
SESSION = "/api/admin/session"
REGISTER = "/api/auth/register"
ADMIN_EMAIL = "quantri@example.com"
OTHER_EMAIL = "nguoidung@example.com"
PASSWORD_VALUE = "matkhau123"
ICT = ZoneInfo("Asia/Ho_Chi_Minh")
# `FakeClock` mặc định ở tests/support.py: 2026-12-06 09:00 UTC = 16:00 ICT cùng ngày.
TODAY_ICT = date(2026, 12, 6)
ZERO_BY_STATUS = {
    "answer": 0,
    "answer_warning": 0,
    "refusal": 0,
    "xa_giao": 0,
    "error": 0,
    "budget": 0,
}


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Router admin đã wire trong `create_app` (ticket 06).
    with TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": "http://localhost:5173"}) as test_client:
        yield test_client


def _register(client: TestClient, email: str) -> None:
    response = client.post(REGISTER, json={"email": email, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text


def _execute(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> None:
    with psycopg.connect(test_database_url) as conn:
        conn.execute(query, params)


def _scalar(test_database_url: str, query: str, params: tuple[object, ...] = ()) -> Any:
    with psycopg.connect(test_database_url) as conn:
        return conn.execute(query, params).fetchone()[0]


def _make_admin(client: TestClient, test_database_url: str) -> int:
    _register(client, ADMIN_EMAIL)
    _execute(test_database_url, "UPDATE accounts SET role = 'admin' WHERE email = %s", (ADMIN_EMAIL,))
    client.cookies.clear()
    response = client.post(SESSION, json={"email": ADMIN_EMAIL, "password": PASSWORD_VALUE})
    assert response.status_code == 200, response.text
    return int(_scalar(test_database_url, "SELECT id FROM accounts WHERE email = %s", (ADMIN_EMAIL,)))


def _make_other_account(client: TestClient, test_database_url: str) -> int:
    _register(client, OTHER_EMAIL)
    client.cookies.clear()
    return int(_scalar(test_database_url, "SELECT id FROM accounts WHERE email = %s", (OTHER_EMAIL,)))


def _ict(day: date, hour: int = 10, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ICT)


def _usage(prompt: int, completion: int, cached: int, reasoning: int) -> dict[str, Any]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cost": 0.0,
        "prompt_tokens_details": {"cached_tokens": cached},
        "completion_tokens_details": {"reasoning_tokens": reasoning},
    }


def _insert_trace(
    test_database_url: str,
    *,
    created_at: datetime,
    status: str = "answer",
    account_id: int | None = None,
    latency_ms: int = 100,
    cost_usd: str = "0",
    degraded: bool = False,
    detail: dict[str, Any] | None = None,
) -> int:
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO traces (
                account_id, question, status, intent, degraded, cost_usd, latency_ms, detail, created_at
            )
            VALUES (%s, %s, %s, 'hoi_dap', %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                account_id,
                "Câu hỏi kiểm thử",
                status,
                degraded,
                cost_usd,
                latency_ms,
                Jsonb(detail or {}),
                created_at,
            ),
        ).fetchone()
    return int(row[0])


def _zero_day(day: str) -> dict[str, Any]:
    return {
        "day": day,
        "turns": 0,
        "cost_usd": 0.0,
        "guests": 0,
        "accounts": 0,
        "by_status": dict(ZERO_BY_STATUS),
        "latency_p50_ms": None,
        "latency_p95_ms": None,
        "tokens": {"prompt": 0, "completion": 0, "cached": 0, "reasoning": 0},
        "cost_unknown": 0,
        "degraded": 0,
        "feedback_up": 0,
        "feedback_down": 0,
    }


def _assert_json_number(value: Any) -> None:
    assert isinstance(value, (int, float))
    assert not isinstance(value, bool)
    assert not isinstance(value, str)


def test_daily_stats_aggregates_days_tokens_feedback_and_period_totals(
    client: TestClient, test_database_url: str
) -> None:
    # Tạo tài khoản thường trước: helper của nó xoá cookie, không được xoá phiên admin vừa login.
    other_id = _make_other_account(client, test_database_url)
    admin_id = _make_admin(client, test_database_url)

    trace_day1 = _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 3)),
        account_id=admin_id,
        latency_ms=100,
        cost_usd="0.10",
        detail={
            "analyzer": {"usage": _usage(10, 5, 3, 2)},
            "generations": [
                {"usage": _usage(20, 7, 4, 1)},
                {"usage": _usage(30, 11, 5, 6)},
            ],
            "chi_phi": {"cost_unknown": True},
        },
    )
    trace_day2 = _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 4)),
        account_id=other_id,
        latency_ms=200,
        cost_usd="0.20",
        degraded=True,
        detail={},
    )
    trace_day2_guest = _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 4), hour=11),
        status="answer_warning",
        account_id=None,
        latency_ms=200,
        cost_usd="0.30",
        detail={"generations": []},
    )
    _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 4), hour=12),
        account_id=admin_id,
        latency_ms=200,
        cost_usd="0",
        detail={"analyzer": {}},
    )
    _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 4), hour=13),
        status="error",
        account_id=None,
        latency_ms=9999,
        cost_usd="0.05",
    )
    _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 4), hour=14),
        status="budget",
        account_id=other_id,
        latency_ms=8888,
        cost_usd="0",
    )
    _insert_trace(
        test_database_url,
        created_at=_ict(date(2026, 12, 6)),
        status="refusal",
        account_id=None,
        latency_ms=50,
        cost_usd="0.01",
    )
    # Feedback/citation bấm vào 2026-12-06 nhưng phải tính theo ngày của trace.
    later = _ict(TODAY_ICT, hour=15)
    _execute(
        test_database_url,
        "INSERT INTO feedback (trace_id, account_id, rating, created_at) VALUES (%s, %s, 1, %s)",
        (trace_day1, admin_id, later),
    )
    _execute(
        test_database_url,
        "INSERT INTO feedback (trace_id, account_id, rating, created_at) VALUES (%s, %s, -1, %s)",
        (trace_day2, other_id, later),
    )
    _execute(
        test_database_url,
        """
        INSERT INTO citation_reports (trace_id, chunk_id, reason, created_at)
        VALUES (%s, 'chunk-1', 'sai_so_hieu', %s)
        """,
        (trace_day2_guest, later),
    )

    # Cửa sổ 4 ngày: 12-03, 12-04, 12-05 (trống), 12-06.
    response = client.get(STATS, params={"days": 4})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"days", "totals"}
    days = payload["days"]
    assert [row["day"] for row in days] == ["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"]

    day1, day2, empty_day, today = days
    assert day1["turns"] == 1
    assert day1["cost_usd"] == pytest.approx(0.10)
    assert day1["guests"] == 0
    assert day1["accounts"] == 1
    assert day1["by_status"] == {**ZERO_BY_STATUS, "answer": 1}
    assert day1["latency_p50_ms"] == 100.0
    assert day1["latency_p95_ms"] == 100.0
    # 1 analyzer + 2 generation: prompt 10+20+30, completion 5+7+11, cached 3+4+5, reasoning 2+1+6.
    assert day1["tokens"] == {"prompt": 60, "completion": 23, "cached": 12, "reasoning": 9}
    assert day1["cost_unknown"] == 1
    assert day1["degraded"] == 0
    assert day1["feedback_up"] == 1
    assert day1["feedback_down"] == 0

    assert day2["turns"] == 5
    assert day2["cost_usd"] == pytest.approx(0.55)
    assert day2["guests"] == 2
    assert day2["accounts"] == 2
    assert day2["by_status"] == {
        **ZERO_BY_STATUS,
        "answer": 2,
        "answer_warning": 1,
        "error": 1,
        "budget": 1,
    }
    # `error`/`budget` (9999/8888 ms) bị loại khỏi percentile nhưng vẫn tính lượt ở trên.
    assert day2["latency_p50_ms"] == 200.0
    assert day2["latency_p95_ms"] == 200.0
    # Trace thiếu `detail`/usage đóng góp 0 token và không làm lỗi truy vấn.
    assert day2["tokens"] == {"prompt": 0, "completion": 0, "cached": 0, "reasoning": 0}
    assert day2["cost_unknown"] == 0
    assert day2["degraded"] == 1
    assert day2["feedback_up"] == 0
    assert day2["feedback_down"] == 2

    assert empty_day == _zero_day("2026-12-05")

    assert today["turns"] == 1
    assert today["guests"] == 1
    assert today["accounts"] == 0
    assert today["by_status"] == {**ZERO_BY_STATUS, "refusal": 1}
    assert today["latency_p50_ms"] == 50.0

    totals = payload["totals"]
    assert "day" not in totals
    assert totals["turns"] == 7
    assert totals["cost_usd"] == pytest.approx(0.66)
    assert totals["guests"] == 3
    # Distinct toàn kỳ (admin xuất hiện hai ngày vẫn tính một), không phải tổng distinct từng ngày (=3).
    assert totals["accounts"] == 2
    assert totals["by_status"] == {
        "answer": 3,
        "answer_warning": 1,
        "refusal": 1,
        "xa_giao": 0,
        "error": 1,
        "budget": 1,
    }
    # Mẫu hợp lệ toàn kỳ là [50, 100, 200, 200, 200] nên p50/p95 đều 200; trung bình
    # p50 từng ngày là (100 + 200 + 50) / 3 ≈ 116.7 nên hai cách tính phân biệt rõ.
    daily_p50s = [row["latency_p50_ms"] for row in days if row["latency_p50_ms"] is not None]
    assert totals["latency_p50_ms"] == 200.0
    assert totals["latency_p95_ms"] == 200.0
    assert totals["latency_p50_ms"] != pytest.approx(sum(daily_p50s) / len(daily_p50s))
    assert totals["tokens"] == {"prompt": 60, "completion": 23, "cached": 12, "reasoning": 9}
    assert totals["cost_unknown"] == 1
    assert totals["degraded"] == 1
    assert totals["feedback_up"] == 1
    assert totals["feedback_down"] == 2

    for row in [*days, totals]:
        _assert_json_number(row["turns"])
        _assert_json_number(row["cost_usd"])
        _assert_json_number(row["guests"])
        _assert_json_number(row["accounts"])
        for count in row["by_status"].values():
            _assert_json_number(count)
        for token_count in row["tokens"].values():
            _assert_json_number(token_count)


def test_daily_stats_assigns_traces_by_ict_calendar_day(client: TestClient, test_database_url: str) -> None:
    _make_admin(client, test_database_url)
    # 17:30 UTC ngày 03/12 là 00:30 ICT ngày 04/12: phải thuộc ngày 04/12 theo lịch ICT.
    _insert_trace(
        test_database_url,
        created_at=datetime(2026, 12, 3, 17, 30, tzinfo=UTC),
        latency_ms=10,
        detail={"generations": {"usage": _usage(99, 99, 99, 99)}},
    )

    response = client.get(STATS, params={"days": 3})
    assert response.status_code == 200, response.text
    days = response.json()["days"]
    assert [row["day"] for row in days] == ["2026-12-04", "2026-12-05", "2026-12-06"]
    assert days[0]["turns"] == 1
    assert days[0]["tokens"] == {"prompt": 0, "completion": 0, "cached": 0, "reasoning": 0}
    assert days[1] == _zero_day("2026-12-05")
    assert days[2] == _zero_day("2026-12-06")


def test_daily_stats_defaults_and_clamps_days(client: TestClient, test_database_url: str) -> None:
    _make_admin(client, test_database_url)

    default_response = client.get(STATS)
    assert default_response.status_code == 200, default_response.text
    default_days = default_response.json()["days"]
    assert len(default_days) == 30
    assert default_days[0]["day"] == (TODAY_ICT - timedelta(days=29)).isoformat()
    assert default_days[-1]["day"] == TODAY_ICT.isoformat()
    assert default_days[-1] == _zero_day(TODAY_ICT.isoformat())

    low_response = client.get(STATS, params={"days": 0})
    assert low_response.status_code == 200, low_response.text
    assert [row["day"] for row in low_response.json()["days"]] == [TODAY_ICT.isoformat()]

    high_response = client.get(STATS, params={"days": 999})
    assert high_response.status_code == 200, high_response.text
    high_days = high_response.json()["days"]
    assert len(high_days) == 90
    assert high_days[0]["day"] == (TODAY_ICT - timedelta(days=89)).isoformat()
    totals = high_response.json()["totals"]
    assert totals["turns"] == 0
    assert totals["latency_p50_ms"] is None
    assert totals["latency_p95_ms"] is None


def test_daily_stats_requires_admin_session(client: TestClient) -> None:
    response = client.get(STATS)
    assert response.status_code == 401
    assert response.json()["detail"] == "Chưa đăng nhập"


def test_daily_stats_rejects_account_demoted_to_user(client: TestClient, test_database_url: str) -> None:
    _make_admin(client, test_database_url)
    assert client.get(STATS).status_code == 200

    _execute(test_database_url, "UPDATE accounts SET role = 'user'")
    response = client.get(STATS)
    assert response.status_code == 403
    assert response.json()["detail"] == "Chỉ admin được truy cập"


def test_daily_stats_p50_differs_from_p95(client: TestClient, test_database_url: str) -> None:
    # Vòng 2: bộ mẫu lệch mạnh để p50 != p95 cho cả ngày lẫn totals; nếu hoán hai
    # percentile thì test này vỡ. `percentile_cont` nội suy tuyến tính: p50 của
    # [10, 20, 30, 40, 1000] là 30, p95 là 40 + 0.8 * (1000 - 40) = 808.
    _make_admin(client, test_database_url)
    for latency_ms in (10, 20, 30, 40, 1000):
        _insert_trace(
            test_database_url,
            created_at=_ict(TODAY_ICT),
            latency_ms=latency_ms,
        )

    response = client.get(STATS, params={"days": 1})
    assert response.status_code == 200, response.text
    payload = response.json()
    day = payload["days"][0]
    assert day["turns"] == 5
    assert day["latency_p50_ms"] == pytest.approx(30.0)
    assert day["latency_p95_ms"] == pytest.approx(808.0)
    assert payload["totals"]["latency_p50_ms"] == pytest.approx(30.0)
    assert payload["totals"]["latency_p95_ms"] == pytest.approx(808.0)
