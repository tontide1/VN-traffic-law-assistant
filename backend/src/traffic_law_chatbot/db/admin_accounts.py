"""Kho quản trị tài khoản: liệt kê, khoá, vai trò, mật khẩu tạm, xoá kèm purge (P5-02).

Mọi lệnh ghi chạy trong một transaction duy nhất trên một kết nối của pool và lấy
advisory lock toàn cục cho thao tác trên tài khoản, để bảo vệ super_admin cuối cùng
không bị đua điều kiện giữa hai request song song.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncCursor
from psycopg.errors import ForeignKeyViolation
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.db.accounts import ADMIN_ROLES, normalize_email
from traffic_law_chatbot.db.oauth_grants import revoke_account_oauth_artifacts

_COLUMNS = "id, email, role, locked, created_at"
_ADVISORY_LOCK_NAME = "traffic_law_admin_accounts"
PURGE_CONVERSATION_TITLE = "Hội thoại đã xoá"
_ROLE_RANK = {"user": 0, "admin": 1, "super_admin": 2}


class AdminAccountNotFound(Exception):
    """Tài khoản đích không tồn tại; tầng API đổi thành 404."""


class AdminRoleForbidden(Exception):
    """Admin thường thao tác trên tài khoản super_admin; tầng API đổi thành 403."""


class AdminAccountProtected(Exception):
    """Vi phạm bảo vệ (super_admin cuối cùng, tự thao tác trên mình); API đổi thành 409."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True, slots=True)
class AdminAccount:
    id: int
    email: str
    role: str
    locked: bool
    created_at: datetime

    @property
    def is_admin(self) -> bool:
        # `is_admin` là dẫn xuất của `role` như ở `db/accounts.py`.
        return self.role in ADMIN_ROLES


class AdminAccountRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def list_accounts(self) -> list[AdminAccount]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_COLUMNS} FROM accounts ORDER BY id")
            rows = await cur.fetchall()
        return [AdminAccount(**row) for row in rows]

    async def get(self, account_id: int) -> AdminAccount | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_COLUMNS} FROM accounts WHERE id = %s", (account_id,))
            row = await cur.fetchone()
        return AdminAccount(**row) if row else None

    async def set_locked(
        self,
        *,
        actor_id: int,
        actor_role: str,
        target_id: int,
        locked: bool,
        now: datetime | None = None,
    ) -> None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await self._lock_accounts(cur)
            target = await self._fetch_for_update(cur, target_id)
            if target is None:
                raise AdminAccountNotFound
            if target.role == "super_admin" and actor_role != "super_admin":
                raise AdminRoleForbidden("Chỉ super_admin được thao tác trên tài khoản super_admin")
            if locked and actor_id == target_id:
                raise AdminAccountProtected("Không thể tự khoá tài khoản của chính mình")
            if locked and target.role == "super_admin" and await self._super_admin_count(cur) <= 1:
                raise AdminAccountProtected("Không thể khoá super_admin cuối cùng")
            await cur.execute(
                "UPDATE accounts SET locked = %s, updated_at = now() WHERE id = %s",
                (locked, target_id),
            )
            if locked:
                await revoke_account_oauth_artifacts(
                    cur,
                    account_id=target_id,
                    now=now or datetime.now(UTC),
                )

    async def set_role(
        self,
        *,
        actor_id: int,
        actor_role: str,
        target_id: int,
        new_role: str,
    ) -> AdminAccount:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await self._lock_accounts(cur)
            target = await self._fetch_for_update(cur, target_id)
            if target is None:
                raise AdminAccountNotFound
            if new_role == target.role:
                return target
            if actor_role != "super_admin" and (new_role == "super_admin" or target.role == "super_admin"):
                raise AdminRoleForbidden("Chỉ super_admin được cấp hoặc thu quyền super_admin")
            if actor_id == target_id and _ROLE_RANK[new_role] < _ROLE_RANK[target.role]:
                raise AdminAccountProtected("Không thể tự hạ quyền của chính mình")
            if target.role == "super_admin" and await self._super_admin_count(cur) <= 1:
                raise AdminAccountProtected("Không thể hạ quyền super_admin cuối cùng")
            await cur.execute(
                f"UPDATE accounts SET role = %s, updated_at = now() WHERE id = %s RETURNING {_COLUMNS}",
                (new_role, target_id),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được tài khoản sau khi đổi vai trò")
        return AdminAccount(**row)

    async def set_password(
        self,
        target_id: int,
        password_hash: str,
        *,
        actor_role: str,
        except_session_id: int | None = None,
        now: datetime | None = None,
    ) -> None:
        """Đặt mật khẩu tạm và thu hồi mọi phiên của tài khoản trong cùng transaction."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            target = await self._fetch_for_update(cur, target_id)
            if target is None:
                raise AdminAccountNotFound
            if target.role == "super_admin" and actor_role != "super_admin":
                raise AdminRoleForbidden("Chỉ super_admin được thao tác trên tài khoản super_admin")
            await cur.execute(
                "UPDATE accounts SET password_hash = %s, updated_at = now() WHERE id = %s",
                (password_hash, target_id),
            )
            if except_session_id is None:
                await cur.execute(
                    "UPDATE sessions SET revoked_at = now() WHERE account_id = %s AND revoked_at IS NULL",
                    (target_id,),
                )
            else:
                await cur.execute(
                    """
                    UPDATE sessions
                    SET revoked_at = now()
                    WHERE account_id = %s AND id <> %s AND revoked_at IS NULL
                    """,
                    (target_id, except_session_id),
                )
            await revoke_account_oauth_artifacts(
                cur,
                account_id=target_id,
                now=now or datetime.now(UTC),
            )

    async def delete(self, *, actor_id: int, actor_role: str, target_id: int, purge_questions: bool) -> None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await self._lock_accounts(cur)
            target = await self._fetch_for_update(cur, target_id)
            if target is None:
                raise AdminAccountNotFound
            if target.role == "super_admin" and actor_role != "super_admin":
                raise AdminRoleForbidden("Chỉ super_admin được thao tác trên tài khoản super_admin")
            if actor_id == target_id:
                raise AdminAccountProtected("Không thể xoá tài khoản của chính mình")
            if target.role == "super_admin" and await self._super_admin_count(cur) <= 1:
                raise AdminAccountProtected("Không thể xoá super_admin cuối cùng")
            if purge_questions:
                await cur.execute("UPDATE traces SET question = NULL WHERE account_id = %s", (target_id,))
                # `turns.question` NOT NULL nên không đặt NULL được: xoá nội dung bằng chuỗi rỗng;
                # các hàng lượt sẽ bị xoá cascade cùng account ngay sau đó trong transaction này.
                await cur.execute(
                    """
                    UPDATE turns SET question = ''
                    WHERE conversation_id IN (SELECT id FROM conversations WHERE account_id = %s)
                    """,
                    (target_id,),
                )
                await cur.execute(
                    "UPDATE conversations SET title = %s WHERE account_id = %s",
                    (PURGE_CONVERSATION_TITLE, target_id),
                )
            try:
                await cur.execute("DELETE FROM accounts WHERE id = %s", (target_id,))
            except ForeignKeyViolation as exc:
                if not (exc.diag.table_name or "").startswith("copilot_"):
                    raise
                raise AdminAccountProtected("Tài khoản có nhật ký Copilot cần lưu giữ. Hãy khóa thay vì xóa.") from exc

    async def has_super_admin(self) -> bool:
        """Còn super_admin nào đăng nhập được (chưa khoá) không."""
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT EXISTS (SELECT 1 FROM accounts WHERE role = 'super_admin' AND NOT locked)")
            row = await cur.fetchone()
        return bool(row and row[0])

    async def bootstrap_super_admin(self, *, email: str, password_hash: str) -> bool:
        """Đảm bảo luôn có super_admin đăng nhập được; trả `True` khi vừa tạo mới/nâng quyền/mở khoá.

        Quyết định (vá review P5): "super_admin tồn tại" nghĩa là còn đăng nhập được
        (`role = 'super_admin' AND NOT locked`). Khi mọi super_admin đều đang khoá,
        bootstrap cứu hệ thống: tài khoản theo `email` đã tồn tại thì nâng `role` về
        `super_admin` và mở khoá (`locked = false`), tuyệt đối không ghi đè
        `password_hash` hiện có; chưa có tài khoản thì tạo mới như thường. Đã có
        super_admin chưa khoá thì không làm gì.
        """
        normalized = normalize_email(email)
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await self._lock_accounts(cur)
            if await self._super_admin_count(cur) > 0:
                return False
            await cur.execute(
                f"SELECT {_COLUMNS} FROM accounts WHERE lower(email) = %s FOR UPDATE",
                (normalized,),
            )
            existing = await cur.fetchone()
            if existing is not None:
                await cur.execute(
                    """
                    UPDATE accounts SET role = 'super_admin', locked = false, updated_at = now()
                    WHERE id = %s
                    """,
                    (existing["id"],),
                )
                return True
            await cur.execute(
                "INSERT INTO accounts (email, password_hash, role) VALUES (%s, %s, 'super_admin')",
                (normalized, password_hash),
            )
            return True

    @staticmethod
    async def _lock_accounts(cur: AsyncCursor[dict[str, Any]]) -> None:
        await cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (_ADVISORY_LOCK_NAME,))

    @staticmethod
    async def _fetch_for_update(cur: AsyncCursor[dict[str, Any]], account_id: int) -> AdminAccount | None:
        await cur.execute(
            f"SELECT {_COLUMNS} FROM accounts WHERE id = %s FOR UPDATE",
            (account_id,),
        )
        row = await cur.fetchone()
        return AdminAccount(**row) if row else None

    @staticmethod
    async def _super_admin_count(cur: AsyncCursor[dict[str, Any]]) -> int:
        # Chỉ đếm super_admin còn đăng nhập được: super_admin đã khoá không cứu được hệ thống
        # khi super_admin hoạt động cuối cùng bị khoá/hạ/xoá.
        await cur.execute("SELECT count(*) AS total FROM accounts WHERE role = 'super_admin' AND NOT locked")
        row = await cur.fetchone()
        return int(row["total"]) if row else 0
