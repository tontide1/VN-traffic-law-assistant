"""Hạn mức lượt hỏi đếm từ `traces`: guest theo IP/giờ, tài khoản theo ngày (ADR-0008).

Trace được đếm theo trạng thái cuối, nhưng trace đang chạy vẫn mang placeholder
`status='error'` + `detail='{}'` nên cũng bị đếm — nhờ đó chặn được race count → insert.
Chỉ bỏ qua lượt do Budget Guard chặn (`status='budget'`) và lỗi hạ tầng/provider/timeout
mà finalize đã ghi `detail.quota_exempt = true`; `detail.reason='client_cancelled'` vẫn đếm.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import Settings

GUEST_QUOTA_WINDOW = timedelta(hours=1)

# Mảnh SQL dùng chung: `detail ->> ...` trả NULL khi thiếu khoá nên phải COALESCE,
# nếu không `NOT (status = 'error' AND NULL)` sẽ loại nhầm mọi trace lỗi khác.
_COUNTED_TRACE_FILTER = """
    status <> 'budget'
    AND NOT (status = 'error' AND COALESCE(detail ->> 'quota_exempt', 'false') = 'true')
"""


@dataclass(frozen=True, slots=True)
class QuotaDecision:
    """Kết quả kiểm hạn mức; tầng API đổi `allowed=False` thành `429 vuot_han_muc`."""

    allowed: bool
    used: int
    limit: int


def local_day_bounds(now: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Khoảng `[đầu ngày, đầu ngày kế)` theo lịch `tz`, quy về UTC để so với `traces.created_at`."""
    start_local = datetime.combine(now.astimezone(tz).date(), datetime.min.time(), tzinfo=tz)
    start = start_local.astimezone(UTC)
    return start, (start_local + timedelta(days=1)).astimezone(UTC)


async def _count_traces(pool: AsyncConnectionPool, where: str, params: tuple[object, ...]) -> int:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(f"SELECT count(*) FROM traces WHERE {where} AND {_COUNTED_TRACE_FILTER}", params)
        row = await cur.fetchone()
    return int(row[0]) if row else 0


async def guest_turn_count(pool: AsyncConnectionPool, *, ip_hash: str, now: datetime) -> int:
    """Số lượt guest của cùng IP hash sau mốc `now - 1h`."""
    # Trace vừa ghi sau khi lấy now vẫn phải được tính nếu đã thấy trong DB.
    return await _count_traces(
        pool,
        "account_id IS NULL AND client_ip_hash = %s AND created_at > %s",
        (ip_hash, now - GUEST_QUOTA_WINDOW),
    )


async def user_turn_count(
    pool: AsyncConnectionPool,
    *,
    account_id: int,
    now: datetime,
    tz: ZoneInfo,
) -> int:
    """Số lượt của tài khoản trong ngày lịch `tz` chứa `now`."""
    start, end = local_day_bounds(now, tz)
    return await _count_traces(
        pool,
        "account_id = %s AND created_at >= %s AND created_at < %s",
        (account_id, start, end),
    )


async def check_guest_quota(
    pool: AsyncConnectionPool,
    *,
    ip_hash: str,
    now: datetime,
    settings: Settings,
) -> QuotaDecision:
    used = await guest_turn_count(pool, ip_hash=ip_hash, now=now)
    return QuotaDecision(allowed=used < settings.guest_hourly_quota, used=used, limit=settings.guest_hourly_quota)


async def check_user_quota(
    pool: AsyncConnectionPool,
    *,
    account_id: int,
    now: datetime,
    tz: ZoneInfo,
    settings: Settings,
) -> QuotaDecision:
    used = await user_turn_count(pool, account_id=account_id, now=now, tz=tz)
    return QuotaDecision(allowed=used < settings.user_daily_quota, used=used, limit=settings.user_daily_quota)
