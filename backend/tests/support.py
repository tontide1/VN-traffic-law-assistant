"""Helper dựng database test trên PostgreSQL thật theo ADR-0009."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.pool import create_pool

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATION_TEST_SUFFIX = "_migration"


async def wait_until_lock_waits(
    pool: AsyncConnectionPool,
    expected: int,
    tasks: Sequence[asyncio.Task[object]],
    table: str = "budget_days",
) -> None:
    deadline = asyncio.get_running_loop().time() + 5
    async with pool.connection() as conn, conn.cursor() as cur:
        while True:
            for task in tasks:
                if task.done():
                    if (error := task.exception()) is not None:
                        raise error
                    raise AssertionError("reserve hoàn tất khi dòng ngân sách còn bị khoá")
            await cur.execute("SELECT pg_stat_clear_snapshot()")
            await cur.execute(
                """
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database()
                  AND wait_event_type = 'Lock'
                  AND query LIKE %s
                """,
                (f'%UPDATE {table}%',),
            )
            row = await cur.fetchone()
            if row is not None and int(row[0]) >= expected:
                return
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("reserve không chờ khoá dòng ngân sách như mong đợi")
            await asyncio.sleep(0.01)

# Dữ liệu mẫu dùng chung giữa fixture và test.
DOC_WITH_TITLE = "168/2024/NĐ-CP"
DOC_WITHOUT_TITLE = "100/2019/NĐ-CP"


class FakeClock:
    """Đồng hồ điều khiển được cho TTL phiên, rate limit, quota và ngân sách."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: int | float) -> None:
        self._now += timedelta(**kwargs)

    def set(self, now: datetime) -> None:
        self._now = now


class DatabaseNotConfigured(RuntimeError):
    """Thiếu TEST_DATABASE_URL: test DB phải báo lỗi, tuyệt đối không `pytest.skip`."""


def resolve_test_database() -> tuple[str, str, str]:
    """Trả (TEST_DATABASE_URL, DSN tới DB `postgres`, tên database test)."""
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        raise DatabaseNotConfigured(
            "TEST_DATABASE_URL chưa được đặt: test DB bắt buộc chạy trên PostgreSQL thật (ADR-0009)"
        )
    info = conninfo_to_dict(url)
    dbname = str(info.get("dbname") or "")
    if not dbname:
        raise DatabaseNotConfigured("TEST_DATABASE_URL thiếu tên database")
    admin = dict(info)
    admin["dbname"] = "postgres"
    return url, make_conninfo(**admin), dbname


def with_dbname(url: str, dbname: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + dbname))


def recreate_database(admin_dsn: str, dbname: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))


def drop_database(admin_dsn: str, dbname: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))


def alembic_config(url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def vector_literal(dim: int = 1024, value: float = 0.0) -> str:
    return "[" + ",".join([str(value)] * dim) + "]"


def run_with_pool[T](database_url: str, scenario: Callable[[AsyncConnectionPool], Awaitable[T]]) -> T:
    """Chạy kịch bản async trên pool riêng của test (project không dùng pytest-asyncio)."""

    async def main() -> T:
        # `min_size` bằng số kết nối lớn nhất một kịch bản giữ cùng lúc: pool tự mở thêm kết nối
        # giữa lúc các transaction đang chờ khoá sẽ đứng yên, làm test race treo tới hết hạn.
        pool = create_pool(database_url, min_size=4, max_size=8)
        await pool.open(wait=True)
        try:
            return await scenario(pool)
        finally:
            await pool.close()

    return asyncio.run(main())
