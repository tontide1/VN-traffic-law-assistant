"""Kho tài khoản: tạo, tra cứu, cập nhật hồ sơ và mật khẩu (ADR-0008)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

ADMIN_ROLES = frozenset({"admin", "super_admin"})
_ACCOUNT_COLUMNS = "id, email, password_hash, display_name, role, locked, mcp_rerank_enabled, created_at"


class EmailExists(Exception):
    """Email đã được đăng ký; tầng API đổi thành 409."""


def normalize_email(email: str) -> str:
    return email.strip().lower()


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    email: str
    password_hash: str
    display_name: str | None
    role: str
    locked: bool
    mcp_rerank_enabled: bool
    created_at: datetime

    @property
    def is_admin(self) -> bool:
        # `is_admin` là dẫn xuất của `role`; cột `accounts.is_admin` cũ không dùng để phân quyền.
        return self.role in ADMIN_ROLES


class AccountRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(self, email: str, password_hash: str) -> Account:
        try:
            async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    f"INSERT INTO accounts (email, password_hash) VALUES (%s, %s) RETURNING {_ACCOUNT_COLUMNS}",
                    (normalize_email(email), password_hash),
                )
                row = await cur.fetchone()
        except UniqueViolation as exc:
            raise EmailExists from exc
        if row is None:
            raise RuntimeError("không nhận được tài khoản vừa tạo")
        return Account(**row)

    async def find_by_email(self, email: str) -> Account | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE lower(email) = %s",
                (normalize_email(email),),
            )
            row = await cur.fetchone()
        return Account(**row) if row else None

    async def get(self, account_id: int) -> Account | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE id = %s", (account_id,))
            row = await cur.fetchone()
        return Account(**row) if row else None

    async def update_display_name(self, account_id: int, display_name: str | None) -> Account | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                UPDATE accounts
                SET display_name = %s, updated_at = now()
                WHERE id = %s
                RETURNING {_ACCOUNT_COLUMNS}
                """,
                (display_name, account_id),
            )
            row = await cur.fetchone()
        return Account(**row) if row else None

    async def update_password(self, account_id: int, password_hash: str) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "UPDATE accounts SET password_hash = %s, updated_at = now() WHERE id = %s",
                (password_hash, account_id),
            )

    async def get_mcp_rerank_enabled(self, account_id: int) -> bool:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT mcp_rerank_enabled FROM accounts WHERE id = %s", (account_id,))
            row = await cur.fetchone()
        return bool(row[0]) if row is not None else False

    async def update_mcp_rerank_enabled(self, account_id: int, enabled: bool) -> bool | None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE accounts
                SET mcp_rerank_enabled = %s, updated_at = now()
                WHERE id = %s
                RETURNING mcp_rerank_enabled
                """,
                (enabled, account_id),
            )
            row = await cur.fetchone()
        return bool(row[0]) if row is not None else None
