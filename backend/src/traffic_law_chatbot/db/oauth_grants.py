"""Kết nối OAuth MCP: liệt kê grant đang hoạt động và thu hồi đồng bộ theo thứ tự khoá account-first (T11)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


class OAuthConnectionNotFound(Exception):
    """Grant không tồn tại; tầng API đổi thành 404."""


class OAuthConnectionForbidden(Exception):
    """Grant thuộc tài khoản khác; tầng API đổi thành 403."""


@dataclass(frozen=True, slots=True)
class OAuthConnection:
    grant_id: int
    client_name: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None


async def revoke_grant_artifacts(cur, *, grant_id: int, now: datetime) -> None:
    """Vô hiệu một grant cùng mọi thế hệ token và authorization code còn hiệu lực của nó."""
    await cur.execute(
        "UPDATE oauth_grants SET revoked_at = COALESCE(revoked_at, %s) WHERE id = %s",
        (now, grant_id),
    )
    await cur.execute(
        "UPDATE oauth_tokens SET revoked_at = COALESCE(revoked_at, %s) WHERE grant_id = %s",
        (now, grant_id),
    )
    await cur.execute(
        "UPDATE oauth_codes SET used_at = COALESCE(used_at, %s) WHERE grant_id = %s",
        (now, grant_id),
    )


async def revoke_account_oauth_artifacts(cur, *, account_id: int, now: datetime) -> None:
    """Vô hiệu toàn bộ grant/token/code và consent đã gắn tài khoản trong cùng giao dịch."""
    await cur.execute(
        "UPDATE oauth_grants SET revoked_at = COALESCE(revoked_at, %s) WHERE account_id = %s",
        (now, account_id),
    )
    await cur.execute(
        """
        UPDATE oauth_tokens
        SET revoked_at = COALESCE(revoked_at, %s)
        WHERE grant_id IN (SELECT id FROM oauth_grants WHERE account_id = %s)
        """,
        (now, account_id),
    )
    await cur.execute(
        "UPDATE oauth_codes SET used_at = COALESCE(used_at, %s) WHERE account_id = %s",
        (now, account_id),
    )
    await cur.execute(
        "UPDATE oauth_consent_requests SET used_at = COALESCE(used_at, %s) WHERE account_id = %s",
        (now, account_id),
    )


class OAuthGrantRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def list_active_connections(self, account_id: int, *, now: datetime) -> list[OAuthConnection]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT g.id AS grant_id,
                       c.client_name,
                       g.created_at,
                       g.expires_at,
                       g.last_used_at
                FROM oauth_grants AS g
                JOIN oauth_clients AS c ON c.client_id = g.client_id
                WHERE g.account_id = %s
                  AND g.revoked_at IS NULL
                  AND g.expires_at > %s
                ORDER BY g.created_at DESC, g.id DESC
                """,
                (account_id, now),
            )
            rows = await cur.fetchall()
        return [OAuthConnection(**row) for row in rows]

    async def revoke_connection(self, *, account_id: int, grant_id: int, now: datetime) -> None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            # Khoá tài khoản trước rồi mới grant, cùng thứ tự với đổi token và thao tác bảo mật tài khoản.
            await cur.execute("SELECT id FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
            await cur.execute(
                "SELECT account_id FROM oauth_grants WHERE id = %s FOR UPDATE",
                (grant_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise OAuthConnectionNotFound
            if int(row["account_id"]) != account_id:
                raise OAuthConnectionForbidden
            await revoke_grant_artifacts(cur, grant_id=grant_id, now=now)
