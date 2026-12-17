"""Kho phiên server-side: tạo, tra cứu theo token băm, thu hồi và dọn hết hạn."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.accounts import Account


def _utc_now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class SessionAccount:
    session_id: int
    account: Account


class SessionRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(
        self,
        account_id: int,
        scope: str,
        token_hash: str,
        expires_at: datetime,
    ) -> int:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO sessions (account_id, scope, token_hash, expires_at)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (account_id, scope, token_hash, expires_at),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được session_id")
        return int(row[0])

    async def find_account(self, token_hash: str, scope: str, *, now: datetime | None = None) -> SessionAccount | None:
        """Chỉ trả phiên còn hạn và chưa thu hồi; tài khoản khoá do tầng API quyết định."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT s.id AS session_id,
                       a.id, a.email, a.password_hash, a.display_name, a.role, a.locked,
                       a.mcp_rerank_enabled, a.created_at
                FROM sessions AS s
                JOIN accounts AS a ON a.id = s.account_id
                WHERE s.token_hash = %s
                  AND s.scope = %s
                  AND s.revoked_at IS NULL
                  AND s.expires_at > %s
                """,
                (token_hash, scope, _utc_now(now)),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        session_id = int(row.pop("session_id"))
        return SessionAccount(session_id=session_id, account=Account(**row))

    async def revoke(self, session_id: int) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "UPDATE sessions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
                (session_id,),
            )

    async def revoke_all(self, account_id: int, except_session_id: int | None = None) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            if except_session_id is None:
                await cur.execute(
                    "UPDATE sessions SET revoked_at = now() WHERE account_id = %s AND revoked_at IS NULL",
                    (account_id,),
                )
            else:
                await cur.execute(
                    """
                    UPDATE sessions
                    SET revoked_at = now()
                    WHERE account_id = %s AND id <> %s AND revoked_at IS NULL
                    """,
                    (account_id, except_session_id),
                )

    async def delete_expired(self, account_id: int, *, now: datetime | None = None) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM sessions WHERE account_id = %s AND expires_at <= %s",
                (account_id, _utc_now(now)),
            )

    async def delete_expired_global(self, *, now: datetime | None = None) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("DELETE FROM sessions WHERE expires_at <= %s", (_utc_now(now),))
