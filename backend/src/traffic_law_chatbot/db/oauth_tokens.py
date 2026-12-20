"""Kho token OAuth 2.1: đổi code/refresh nguyên tử, phát hiện replay và xác minh access token (T10)."""

from __future__ import annotations

from datetime import datetime, timedelta

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.oauth_grants import revoke_grant_artifacts
from traffic_law_chatbot.oauth.consent import generate_oauth_token, hash_oauth_secret
from traffic_law_chatbot.oauth.tokens import (
    OAUTH_ACCESS_TTL,
    OAuthAccessContext,
    OAuthAccessInsufficientScope,
    OAuthTokenError,
    OAuthTokenPair,
    verify_pkce,
)

_GRANT_COLUMNS = "id, account_id, client_id, resource, scope, expires_at, revoked_at"
OAUTH_LAST_USED_UPDATE_INTERVAL = timedelta(minutes=1)


class OAuthTokenRepository:
    """Mọi thao tác ghi khoá theo thứ tự account → grant → code/token rồi kiểm lại sau khi khoá."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def exchange_authorization_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str,
        resource: str,
        scope: str | None,
        now: datetime,
        expected_resource: str,
        access_ttl: timedelta = OAUTH_ACCESS_TTL,
    ) -> OAuthTokenPair:
        code_hash = hash_oauth_secret(code)
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            # Đọc định vị trước để biết account/grant, sau đó khoá đúng thứ tự account → grant → code.
            await cur.execute(
                "SELECT account_id, grant_id FROM oauth_codes WHERE code_hash = %s",
                (code_hash,),
            )
            locator = await cur.fetchone()
            if locator is None:
                raise OAuthTokenError("invalid_grant", "Authorization code không hợp lệ")
            account_id = int(locator["account_id"])
            grant_id = int(locator["grant_id"])

            await cur.execute("SELECT id, locked FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
            account = await cur.fetchone()
            if account is None or account["locked"]:
                raise OAuthTokenError("invalid_grant", "Tài khoản không còn hợp lệ")

            await cur.execute(f"SELECT {_GRANT_COLUMNS} FROM oauth_grants WHERE id = %s FOR UPDATE", (grant_id,))
            grant = await cur.fetchone()
            await cur.execute(
                """
                SELECT code_hash, grant_id, client_id, account_id, redirect_uri, resource, scope,
                       code_challenge, code_challenge_method, expires_at, used_at
                FROM oauth_codes
                WHERE code_hash = %s
                FOR UPDATE
                """,
                (code_hash,),
            )
            code_row = await cur.fetchone()
            if grant is None or code_row is None:
                raise OAuthTokenError("invalid_grant", "Authorization code không hợp lệ")
            if int(code_row["account_id"]) != account_id or int(code_row["grant_id"]) != grant_id:
                raise OAuthTokenError("invalid_grant", "Authorization code không hợp lệ")
            await cur.execute(
                "SELECT client_id, redirect_uris, token_endpoint_auth_method "
                "FROM oauth_clients WHERE client_id = %s",
                (client_id,),
            )
            client = await cur.fetchone()
            if client is None or client["token_endpoint_auth_method"] != "none":
                raise OAuthTokenError("invalid_client", "client_id không hợp lệ")
            if code_row["client_id"] != client_id or grant["client_id"] != client_id:
                raise OAuthTokenError("invalid_grant", "Authorization code không thuộc client này")
            if code_row["redirect_uri"] != redirect_uri or redirect_uri not in tuple(client["redirect_uris"]):
                raise OAuthTokenError("invalid_grant", "redirect_uri không khớp yêu cầu uỷ quyền")
            if code_row["code_challenge_method"] != "S256" or not verify_pkce(
                code_verifier, code_row["code_challenge"]
            ):
                raise OAuthTokenError("invalid_grant", "PKCE code_verifier không hợp lệ")
            if (
                resource != expected_resource
                or code_row["resource"] != expected_resource
                or grant["resource"] != expected_resource
            ):
                raise OAuthTokenError("invalid_target", "resource không khớp máy chủ tài nguyên MCP")
            if scope is not None and scope != code_row["scope"]:
                raise OAuthTokenError("invalid_scope", "scope không khớp yêu cầu uỷ quyền")
            if grant["scope"] != code_row["scope"]:
                raise OAuthTokenError("invalid_grant", "scope của grant không khớp authorization code")
            if grant["revoked_at"] is not None or grant["expires_at"] <= now:
                raise OAuthTokenError("invalid_grant", "Grant đã hết hạn hoặc bị thu hồi")

            if code_row["used_at"] is not None:
                # Chỉ thu hồi khi đúng client và PKCE; commit trước khi trả lỗi để tránh rollback.
                await revoke_grant_artifacts(cur, grant_id=grant_id, now=now)
                await conn.commit()
                raise OAuthTokenError("invalid_grant", "Authorization code đã được sử dụng")
            if code_row["expires_at"] <= now:
                raise OAuthTokenError("invalid_grant", "Authorization code đã hết hạn")

            await cur.execute(
                "UPDATE oauth_codes SET used_at = %s WHERE code_hash = %s AND used_at IS NULL",
                (now, code_hash),
            )
            if cur.rowcount != 1:
                raise OAuthTokenError("invalid_grant", "Authorization code đã được sử dụng")

            access_token = generate_oauth_token()
            refresh_token = generate_oauth_token()
            access_expires_at = min(now + access_ttl, grant["expires_at"])
            await cur.execute(
                """
                INSERT INTO oauth_tokens (
                    grant_id, access_token_hash, refresh_token_hash, access_expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    grant_id,
                    hash_oauth_secret(access_token),
                    hash_oauth_secret(refresh_token),
                    access_expires_at,
                    now,
                ),
            )
            await cur.execute("UPDATE oauth_grants SET last_used_at = %s WHERE id = %s", (now, grant_id))
            await cur.execute("UPDATE oauth_clients SET last_used_at = %s WHERE client_id = %s", (now, client_id))
            return _token_pair(
                access_token=access_token,
                refresh_token=refresh_token,
                expires_in=_expires_in(now, access_expires_at),
                scope=str(code_row["scope"]),
                grant_id=grant_id,
                account_id=account_id,
            )

    async def rotate_refresh_token(
        self,
        *,
        refresh_token: str,
        client_id: str,
        resource: str,
        scope: str | None,
        now: datetime,
        expected_resource: str,
        access_ttl: timedelta = OAUTH_ACCESS_TTL,
    ) -> OAuthTokenPair:
        refresh_hash = hash_oauth_secret(refresh_token)
        replay_detected = False
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT g.account_id, g.id AS grant_id
                FROM oauth_tokens AS t
                JOIN oauth_grants AS g ON g.id = t.grant_id
                WHERE t.refresh_token_hash = %s
                """,
                (refresh_hash,),
            )
            locator = await cur.fetchone()
            if locator is None:
                raise OAuthTokenError("invalid_grant", "Refresh token không hợp lệ")
            account_id = int(locator["account_id"])
            grant_id = int(locator["grant_id"])

            await cur.execute("SELECT id, locked FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
            account = await cur.fetchone()
            if account is None or account["locked"]:
                raise OAuthTokenError("invalid_grant", "Tài khoản không còn hợp lệ")

            await cur.execute(f"SELECT {_GRANT_COLUMNS} FROM oauth_grants WHERE id = %s FOR UPDATE", (grant_id,))
            grant = await cur.fetchone()
            await cur.execute(
                """
                SELECT id, grant_id, access_expires_at, used_at, revoked_at
                FROM oauth_tokens
                WHERE refresh_token_hash = %s
                FOR UPDATE
                """,
                (refresh_hash,),
            )
            token_row = await cur.fetchone()
            if grant is None or token_row is None or int(token_row["grant_id"]) != grant_id:
                raise OAuthTokenError("invalid_grant", "Refresh token không hợp lệ")
            if int(grant["account_id"]) != account_id:
                raise OAuthTokenError("invalid_grant", "Refresh token không hợp lệ")

            await cur.execute(
                "SELECT client_id, token_endpoint_auth_method FROM oauth_clients WHERE client_id = %s",
                (client_id,),
            )
            client = await cur.fetchone()
            if client is None or client["token_endpoint_auth_method"] != "none":
                raise OAuthTokenError("invalid_client", "client_id không hợp lệ")
            if grant["client_id"] != client_id:
                raise OAuthTokenError("invalid_grant", "Refresh token không thuộc client này")
            if resource != expected_resource or grant["resource"] != expected_resource:
                raise OAuthTokenError("invalid_target", "resource không khớp máy chủ tài nguyên MCP")
            if scope is not None and scope != grant["scope"]:
                raise OAuthTokenError("invalid_scope", "Refresh không được mở rộng hoặc đổi scope")

            if token_row["used_at"] is not None:
                # Replay refresh token đã xoay: thu hồi toàn bộ grant và commit trước khi trả lỗi.
                await revoke_grant_artifacts(cur, grant_id=grant_id, now=now)
                replay_detected = True
            else:
                if token_row["revoked_at"] is not None:
                    raise OAuthTokenError("invalid_grant", "Refresh token đã bị thu hồi")
                if grant["revoked_at"] is not None or grant["expires_at"] <= now:
                    raise OAuthTokenError("invalid_grant", "Grant đã hết hạn hoặc bị thu hồi")

                await cur.execute(
                    "UPDATE oauth_tokens SET used_at = %s, revoked_at = %s WHERE id = %s AND used_at IS NULL",
                    (now, now, int(token_row["id"])),
                )
                if cur.rowcount != 1:
                    raise OAuthTokenError("invalid_grant", "Refresh token đã được sử dụng")

                access_token = generate_oauth_token()
                new_refresh_token = generate_oauth_token()
                access_expires_at = min(now + access_ttl, grant["expires_at"])
                await cur.execute(
                    """
                    INSERT INTO oauth_tokens (
                        grant_id, access_token_hash, refresh_token_hash, access_expires_at, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        grant_id,
                        hash_oauth_secret(access_token),
                        hash_oauth_secret(new_refresh_token),
                        access_expires_at,
                        now,
                    ),
                )
                await cur.execute("UPDATE oauth_grants SET last_used_at = %s WHERE id = %s", (now, grant_id))
                await cur.execute("UPDATE oauth_clients SET last_used_at = %s WHERE client_id = %s", (now, client_id))
                return _token_pair(
                    access_token=access_token,
                    refresh_token=new_refresh_token,
                    expires_in=_expires_in(now, access_expires_at),
                    scope=str(grant["scope"]),
                    grant_id=grant_id,
                    account_id=account_id,
                )
        if replay_detected:
            raise OAuthTokenError("invalid_grant", "Refresh token đã được sử dụng; kết nối đã bị thu hồi")
        raise OAuthTokenError("invalid_grant", "Refresh token không hợp lệ")

    async def verify_access_token(
        self,
        *,
        token_hash: str,
        expected_resource: str,
        required_scope: str,
        now: datetime,
    ) -> OAuthAccessContext | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT t.id AS token_id,
                       t.grant_id,
                       t.access_expires_at,
                       t.revoked_at AS token_revoked_at,
                       g.account_id,
                       g.client_id,
                       g.resource,
                       g.scope,
                       g.last_used_at,
                       g.expires_at AS grant_expires_at,
                       g.revoked_at AS grant_revoked_at,
                       a.locked
                FROM oauth_tokens AS t
                JOIN oauth_grants AS g ON g.id = t.grant_id
                JOIN accounts AS a ON a.id = g.account_id
                WHERE t.access_token_hash = %s
                """,
                (token_hash,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            if row["token_revoked_at"] is not None or row["access_expires_at"] <= now:
                return None
            if row["grant_revoked_at"] is not None or row["grant_expires_at"] <= now:
                return None
            if row["locked"]:
                return None
            if row["resource"] != expected_resource:
                return None
            if required_scope not in str(row["scope"]).split():
                raise OAuthAccessInsufficientScope
            cutoff = now - OAUTH_LAST_USED_UPDATE_INTERVAL
            if row["last_used_at"] is None or row["last_used_at"] <= cutoff:
                await cur.execute(
                    """
                    UPDATE oauth_grants SET last_used_at = %s
                    WHERE id = %s AND (last_used_at IS NULL OR last_used_at <= %s)
                    """,
                    (now, row["grant_id"], cutoff),
                )
            return OAuthAccessContext(
                token_id=int(row["token_id"]),
                grant_id=int(row["grant_id"]),
                account_id=int(row["account_id"]),
                client_id=str(row["client_id"]),
                scope=str(row["scope"]),
                resource=str(row["resource"]),
            )


def _token_pair(
    *,
    access_token: str,
    refresh_token: str,
    expires_in: int,
    scope: str,
    grant_id: int,
    account_id: int,
) -> OAuthTokenPair:
    return OAuthTokenPair(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="Bearer",
        expires_in=expires_in,
        scope=scope,
        grant_id=grant_id,
        account_id=account_id,
    )


def _expires_in(now: datetime, access_expires_at: datetime) -> int:
    return max(1, int((access_expires_at - now).total_seconds()))
