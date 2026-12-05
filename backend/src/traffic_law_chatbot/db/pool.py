"""Pool kết nối async psycopg dùng chung cho ứng dụng (ADR-0004, ADR-0009)."""

from __future__ import annotations

from psycopg_pool import AsyncConnectionPool

DEFAULT_MIN_SIZE = 1
DEFAULT_MAX_SIZE = 5


def create_pool(dsn: str, *, min_size: int = DEFAULT_MIN_SIZE, max_size: int = DEFAULT_MAX_SIZE) -> AsyncConnectionPool:
    """Tạo pool chưa mở; lifespan của ứng dụng chịu trách nhiệm open/close."""
    return AsyncConnectionPool(dsn, min_size=min_size, max_size=max_size, open=False)
