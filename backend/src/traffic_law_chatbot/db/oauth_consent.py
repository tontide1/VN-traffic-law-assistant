"""Kho giao dịch consent OAuth 2.1: tạo yêu cầu, ràng buộc tài khoản, tiêu thụ một lần và cấp grant/code."""

from __future__ import annotations

import hmac
from dataclasses import dataclass, replace
from datetime import datetime

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.oauth_clients import mark_client_used
from traffic_law_chatbot.security.sessions import USER_SCOPE

EXPIRED_CONSENT_CLEANUP_BATCH = 100
_CONSENT_COLUMNS = (
    "request_id_hash, client_id, redirect_uri, resource, scope, code_challenge, state, "
    "csrf_nonce_hash, account_id, session_id, created_at, expires_at, used_at"
)


class ConsentRequestUnavailable(Exception):
    """Yêu cầu consent không tồn tại, đã hết hạn hoặc đã được xử lý; tầng API trả 410."""


class ConsentRequestForbidden(Exception):
    """Sai tài khoản/phiên hoặc nonce; tầng API trả 403."""


class ConsentAccountUnavailable(Exception):
    """Tài khoản không còn hợp lệ (bị khoá/xoá); tầng API trả 403."""


class ConsentClientUnavailable(Exception):
    """Client không còn tồn tại sau bước tra cứu; tầng API trả 400 invalid_request."""


_DELETE_EXPIRED_CONSENTS_SQL = """
    WITH expired AS (
        SELECT request_id_hash
        FROM oauth_consent_requests
        WHERE expires_at <= %s
        ORDER BY expires_at, request_id_hash
        LIMIT %s
        FOR UPDATE SKIP LOCKED
    )
    DELETE FROM oauth_consent_requests AS consent
    USING expired
    WHERE consent.request_id_hash = expired.request_id_hash
"""


@dataclass(frozen=True, slots=True)
class OAuthConsentRequest:
    request_id_hash: str
    client_id: str
    redirect_uri: str
    resource: str
    scope: str
    code_challenge: str
    state: str | None
    csrf_nonce_hash: str | None
    account_id: int | None
    session_id: int | None
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None


@dataclass(frozen=True, slots=True)
class OAuthConsentDecision:
    request: OAuthConsentRequest
    grant_id: int | None


class OAuthConsentRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(
        self,
        *,
        request_id_hash: str,
        client_id: str,
        redirect_uri: str,
        resource: str,
        scope: str,
        code_challenge: str,
        state: str | None,
        created_at: datetime,
        expires_at: datetime,
    ) -> None:
        """Đánh dấu client vừa dùng trước khi chèn consent và dọn một lô consent hết hạn trong cùng transaction."""
        async with self._pool.connection() as conn, conn.cursor() as cur:
            if not await mark_client_used(cur, client_id=client_id, used_at=created_at):
                raise ConsentClientUnavailable
            await cur.execute(
                _DELETE_EXPIRED_CONSENTS_SQL,
                (created_at, EXPIRED_CONSENT_CLEANUP_BATCH),
            )
            await cur.execute(
                """
                INSERT INTO oauth_consent_requests (
                    request_id_hash, client_id, redirect_uri, resource, scope, code_challenge,
                    state, created_at, expires_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    request_id_hash,
                    client_id,
                    redirect_uri,
                    resource,
                    scope,
                    code_challenge,
                    state,
                    created_at,
                    expires_at,
                ),
            )

    async def bind_account_and_issue_nonce(
        self,
        *,
        request_id_hash: str,
        account_id: int,
        session_id: int,
        nonce_hash: str,
        now: datetime,
    ) -> OAuthConsentRequest:
        """Khoá tài khoản trước rồi mới chạm consent để cùng thứ tự với thao tác bảo mật."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("SELECT id, locked FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
            account = await cur.fetchone()
            if account is None or account["locked"]:
                raise ConsentAccountUnavailable
            await self._require_live_session(cur, account_id=account_id, session_id=session_id, now=now)
            await cur.execute(
                f"SELECT {_CONSENT_COLUMNS} FROM oauth_consent_requests "
                "WHERE request_id_hash = %s FOR UPDATE",
                (request_id_hash,),
            )
            row = await cur.fetchone()
            if row is None:
                raise ConsentRequestUnavailable
            request = OAuthConsentRequest(**row)
            if request.used_at is not None or request.expires_at <= now:
                raise ConsentRequestUnavailable
            if request.account_id is not None and request.account_id != account_id:
                raise ConsentRequestForbidden
            if request.session_id is not None and request.session_id != session_id:
                raise ConsentRequestForbidden
            await cur.execute(
                """
                UPDATE oauth_consent_requests
                SET account_id = %s, session_id = %s, csrf_nonce_hash = %s
                WHERE request_id_hash = %s
                """,
                (account_id, session_id, nonce_hash, request_id_hash),
            )
            return replace(
                request,
                account_id=account_id,
                session_id=session_id,
                csrf_nonce_hash=nonce_hash,
            )

    async def consume_decision(
        self,
        *,
        request_id_hash: str,
        account_id: int,
        session_id: int,
        nonce_hash: str,
        decision: str,
        now: datetime,
        grant_expires_at: datetime,
        code_hash: str,
        code_expires_at: datetime,
    ) -> OAuthConsentDecision:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            # Khoá tài khoản trước: thao tác bảo mật (đổi mật khẩu/khoá tài khoản) cũng khoá theo
            # thứ tự này rồi mới thu hồi grant/code/consent, nên không có cửa sổ hồi sinh quyền.
            await cur.execute("SELECT id, locked FROM accounts WHERE id = %s FOR UPDATE", (account_id,))
            account = await cur.fetchone()
            if account is None or account["locked"]:
                raise ConsentAccountUnavailable
            await self._require_live_session(cur, account_id=account_id, session_id=session_id, now=now)
            await cur.execute(
                f"SELECT {_CONSENT_COLUMNS} FROM oauth_consent_requests "
                "WHERE request_id_hash = %s FOR UPDATE",
                (request_id_hash,),
            )
            row = await cur.fetchone()
            if row is None:
                raise ConsentRequestUnavailable
            request = OAuthConsentRequest(**row)
            if request.used_at is not None or request.expires_at <= now:
                raise ConsentRequestUnavailable
            if request.account_id != account_id:
                raise ConsentRequestForbidden
            if request.session_id is not None and request.session_id != session_id:
                raise ConsentRequestForbidden
            if request.csrf_nonce_hash is None or not hmac.compare_digest(request.csrf_nonce_hash, nonce_hash):
                raise ConsentRequestForbidden
            # Tiêu thụ một lần kể cả khi người dùng từ chối.
            await cur.execute(
                "UPDATE oauth_consent_requests SET used_at = %s WHERE request_id_hash = %s",
                (now, request_id_hash),
            )
            consumed = replace(request, used_at=now)
            if decision == "deny":
                return OAuthConsentDecision(request=consumed, grant_id=None)
            await cur.execute(
                """
                INSERT INTO oauth_grants (account_id, client_id, resource, scope, created_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (account_id, request.client_id, request.resource, request.scope, now, grant_expires_at),
            )
            grant_row = await cur.fetchone()
            if grant_row is None:
                raise RuntimeError("không nhận được grant OAuth vừa tạo")
            grant_id = int(grant_row["id"])
            await cur.execute(
                """
                INSERT INTO oauth_codes (
                    code_hash, grant_id, client_id, account_id, redirect_uri, resource, scope,
                    code_challenge, code_challenge_method, created_at, expires_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'S256', %s, %s)
                """,
                (
                    code_hash,
                    grant_id,
                    request.client_id,
                    account_id,
                    request.redirect_uri,
                    request.resource,
                    request.scope,
                    request.code_challenge,
                    now,
                    code_expires_at,
                ),
            )
            return OAuthConsentDecision(request=consumed, grant_id=grant_id)

    @staticmethod
    async def _require_live_session(cur, *, account_id: int, session_id: int, now: datetime) -> None:
        await cur.execute(
            """
            SELECT 1
            FROM sessions
            WHERE id = %s AND account_id = %s AND scope = %s
              AND revoked_at IS NULL AND expires_at > %s
            """,
            (session_id, account_id, USER_SCOPE, now),
        )
        if await cur.fetchone() is None:
            raise ConsentRequestForbidden
