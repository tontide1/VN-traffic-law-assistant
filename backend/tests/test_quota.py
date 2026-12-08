"""Hạn mức lượt hỏi đếm từ `traces` trên PostgreSQL thật (P4-03 / ADR-0008)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from tests.support import FakeClock, run_with_pool
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.quota import (
    QuotaDecision,
    check_guest_quota,
    check_user_quota,
    guest_turn_count,
    user_turn_count,
)

IP_A = "v1:guest-a"
IP_B = "v1:guest-b"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _account(database_url: str, email: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO accounts (email, password_hash) VALUES (%s, 'x') RETURNING id",
            (email,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _trace(
    database_url: str,
    *,
    created_at: datetime,
    status: str = "answer",
    account_id: int | None = None,
    ip_hash: str | None = IP_A,
    detail: dict[str, object] | None = None,
) -> None:
    """Chèn trace với `created_at` tường minh để test ranh giới giờ/ngày tất định."""
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO traces (account_id, client_ip_hash, question, status, detail, created_at)
            VALUES (%s, %s, 'câu hỏi', %s, %s, %s)
            """,
            (account_id, ip_hash, status, Jsonb(detail or {}), created_at),
        )


def test_guest_counts_every_status_except_budget_and_exempt_errors(
    test_database_url: str, fake_clock: FakeClock
) -> None:
    now = fake_clock.now()
    created_at = now - timedelta(minutes=5)
    counted = (
        {"status": "answer"},
        {"status": "answer_warning"},
        {"status": "refusal"},
        {"status": "xa_giao"},
        # Trace đang chạy: placeholder `error` + `detail='{}'` phải bị đếm.
        {"status": "error"},
        # Client huỷ giữa lượt vẫn bị đếm.
        {"status": "error", "detail": {"reason": "client_cancelled"}},
    )
    ignored = (
        # Budget Guard chặn: không tính vào hạn mức.
        {"status": "budget"},
        # Lỗi hạ tầng/provider/timeout do finalize miễn trừ.
        {"status": "error", "detail": {"reason": "provider_timeout", "quota_exempt": True}},
    )
    for case in counted + ignored:
        _trace(test_database_url, created_at=created_at, **case)

    count = run_with_pool(
        test_database_url,
        lambda pool: guest_turn_count(pool, ip_hash=IP_A, now=now),
    )
    assert count == len(counted)


def test_guest_window_is_last_hour_for_the_same_ip_and_guests_only(
    test_database_url: str, fake_clock: FakeClock
) -> None:
    now = fake_clock.now()
    account_id = _account(test_database_url, "window@example.com")
    # Đúng 1 giờ trước nằm ngoài cửa sổ.
    _trace(test_database_url, created_at=now - timedelta(hours=1))
    _trace(test_database_url, created_at=now - timedelta(minutes=59))
    _trace(test_database_url, created_at=now)
    # Lượt khác đã ghi trace sau khi lấy now nhưng trước khi chạy truy vấn quota.
    _trace(test_database_url, created_at=now + timedelta(milliseconds=50))
    _trace(test_database_url, created_at=now - timedelta(minutes=5), ip_hash=IP_B)
    _trace(test_database_url, created_at=now - timedelta(minutes=5), account_id=account_id)

    assert run_with_pool(test_database_url, lambda pool: guest_turn_count(pool, ip_hash=IP_A, now=now)) == 3
    assert run_with_pool(test_database_url, lambda pool: guest_turn_count(pool, ip_hash=IP_B, now=now)) == 1


def test_user_count_follows_local_day_of_app_timezone(test_database_url: str, fake_clock: FakeClock) -> None:
    now = fake_clock.now()
    other_account = _account(test_database_url, "other@example.com")
    account_id = _account(test_database_url, "day@example.com")
    # 16:00 giờ VN ngày 2026-12-06 → ngày lịch bắt đầu 2026-12-05 17:00 UTC.
    day_start = datetime(2026, 12, 5, 17, 0, tzinfo=UTC)
    day_end = datetime(2026, 12, 6, 17, 0, tzinfo=UTC)
    _trace(test_database_url, created_at=day_start, account_id=account_id)
    _trace(test_database_url, created_at=day_start - timedelta(seconds=1), account_id=account_id)
    _trace(test_database_url, created_at=now, account_id=account_id)
    _trace(test_database_url, created_at=day_end, account_id=account_id)
    _trace(test_database_url, created_at=now, account_id=other_account)

    count = run_with_pool(
        test_database_url,
        lambda pool: user_turn_count(pool, account_id=account_id, now=now, tz=TZ),
    )
    assert count == 2


def test_quota_decisions_use_settings_limits_and_keep_guest_and_user_separate(
    test_database_url: str, fake_clock: FakeClock
) -> None:
    now = fake_clock.now()
    account_id = _account(test_database_url, "quota@example.com")
    other_account = _account(test_database_url, "quota-2@example.com")
    settings = Settings(guest_hourly_quota=2, user_daily_quota=1)
    for _ in range(2):
        _trace(test_database_url, created_at=now - timedelta(minutes=1))
    _trace(test_database_url, created_at=now, account_id=account_id, ip_hash=None)

    async def scenario(pool):
        return {
            "guest_full": await check_guest_quota(pool, ip_hash=IP_A, now=now, settings=settings),
            "guest_other_ip": await check_guest_quota(pool, ip_hash=IP_B, now=now, settings=settings),
            "user_full": await check_user_quota(
                pool, account_id=account_id, now=now, tz=TZ, settings=settings
            ),
            "user_other": await check_user_quota(
                pool, account_id=other_account, now=now, tz=TZ, settings=settings
            ),
        }

    decisions = run_with_pool(test_database_url, scenario)
    assert decisions["guest_full"] == QuotaDecision(allowed=False, used=2, limit=2)
    assert decisions["guest_other_ip"] == QuotaDecision(allowed=True, used=0, limit=2)
    assert decisions["user_full"] == QuotaDecision(allowed=False, used=1, limit=1)
    assert decisions["user_other"] == QuotaDecision(allowed=True, used=0, limit=1)
