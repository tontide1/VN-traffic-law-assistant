"""Kho client OAuth đăng ký động: tạo, đếm theo HMAC IP và dọn client chưa dùng."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

_CLIENT_COLUMNS = (
    "client_id, client_name, redirect_uris, token_endpoint_auth_method, created_at, client_ip_hash, last_used_at"
)


@dataclass(frozen=True, slots=True)
class OAuthClient:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    token_endpoint_auth_method: str
    created_at: datetime
    client_ip_hash: str
    last_used_at: datetime | None


def _client_from_row(row: dict[str, Any]) -> OAuthClient:
    return OAuthClient(
        client_id=row["client_id"],
        client_name=row["client_name"],
        redirect_uris=tuple(row["redirect_uris"]),
        token_endpoint_auth_method=row["token_endpoint_auth_method"],
        created_at=row["created_at"],
        client_ip_hash=row["client_ip_hash"],
        last_used_at=row["last_used_at"],
    )


class OAuthClientRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(
        self,
        *,
        client_id: str,
        client_name: str,
        redirect_uris: tuple[str, ...],
        token_endpoint_auth_method: str,
        client_ip_hash: str,
        created_at: datetime,
    ) -> OAuthClient:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                INSERT INTO oauth_clients (
                    client_id, client_name, redirect_uris, token_endpoint_auth_method,
                    client_ip_hash, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING {_CLIENT_COLUMNS}
                """,
                (
                    client_id,
                    client_name,
                    list(redirect_uris),
                    token_endpoint_auth_method,
                    client_ip_hash,
                    created_at,
                ),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được client OAuth vừa tạo")
        return _client_from_row(row)

    async def get(self, client_id: str) -> OAuthClient | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"SELECT {_CLIENT_COLUMNS} FROM oauth_clients WHERE client_id = %s",
                (client_id,),
            )
            row = await cur.fetchone()
        return _client_from_row(row) if row else None

    async def touch_last_used(self, client_id: str, used_at: datetime) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "UPDATE oauth_clients SET last_used_at = %s WHERE client_id = %s",
                (used_at, client_id),
            )

    async def count_for_ip(self, client_ip_hash: str) -> int:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT count(*) FROM oauth_clients WHERE client_ip_hash = %s",
                (client_ip_hash,),
            )
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def prune_unused_clients(self, *, now: datetime, older_than: timedelta) -> int:
        cutoff = now - older_than
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM oauth_clients WHERE last_used_at IS NULL AND created_at < %s",
                (cutoff,),
            )
            return max(0, cur.rowcount or 0)
