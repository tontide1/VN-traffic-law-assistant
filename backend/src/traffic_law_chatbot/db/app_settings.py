"""Kho cấu hình ứng dụng lưu mã hoá trong bảng `settings` (P5-04, spec §2.4)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.security.settings_crypto import SettingsKeyNotConfigured, open_, settings_ready

LOGGER = logging.getLogger(__name__)

OPENROUTER_API_KEY_SETTING = "openrouter_api_key"
_COLUMNS = "key, ciphertext, nonce, version, updated_at, updated_by"


@dataclass(frozen=True, slots=True)
class AppSettingRecord:
    key: str
    ciphertext: bytes
    nonce: bytes
    version: int
    updated_at: datetime
    updated_by: str | None


@dataclass(frozen=True, slots=True)
class ResolvedOpenRouterKey:
    """Khoá OpenRouter đang thực sự dùng sau khi xét DB rồi đến env dự phòng."""

    plaintext: str | None
    source: Literal["db", "env"] | None
    decrypt_failed: bool
    ready: bool
    record: AppSettingRecord | None


class AppSettingsRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, key: str) -> AppSettingRecord | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(f"SELECT {_COLUMNS} FROM settings WHERE key = %s", (key,))
            row = await cur.fetchone()
        return AppSettingRecord(**row) if row else None

    async def put(
        self,
        key: str,
        ciphertext: bytes,
        nonce: bytes,
        version: int,
        updated_by: str | None,
    ) -> AppSettingRecord:
        """Ghi đè khoá đã mã hoá ở `version` cho trước (caller tính `version` tăng dần)."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO settings (key, ciphertext, nonce, version, updated_at, updated_by)
                VALUES (%s, %s, %s, %s, now(), %s)
                ON CONFLICT (key) DO UPDATE SET
                    ciphertext = EXCLUDED.ciphertext,
                    nonce = EXCLUDED.nonce,
                    version = EXCLUDED.version,
                    updated_at = now(),
                    updated_by = EXCLUDED.updated_by
                RETURNING """
                + _COLUMNS,
                (key, ciphertext, nonce, version, updated_by),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được dòng settings vừa ghi")
        return AppSettingRecord(**row)


async def resolve_openrouter_key(pool: AsyncConnectionPool, settings: Settings) -> ResolvedOpenRouterKey:
    """DB (nếu giải mã được) thắng env; giải mã hỏng thì rơi xuống `OPENROUTER_API_KEY`."""
    ready = settings_ready(settings)
    record = await AppSettingsRepository(pool).get(OPENROUTER_API_KEY_SETTING)
    env_key = settings.openrouter_api_key.get_secret_value()
    decrypt_failed = False
    if record is not None:
        plaintext: str | None = None
        if ready:
            try:
                plaintext = open_(record.ciphertext, record.nonce, record.version, settings)
            except SettingsKeyNotConfigured:  # pragma: no cover - `ready` đã chặn
                plaintext = None
        if plaintext:
            return ResolvedOpenRouterKey(plaintext, "db", False, ready, record)
        decrypt_failed = True
        LOGGER.warning("không giải mã được khoá OpenRouter đã lưu; sẽ dùng khoá dự phòng nếu có")
    if env_key:
        return ResolvedOpenRouterKey(env_key, "env", decrypt_failed, ready, record)
    return ResolvedOpenRouterKey(None, None, decrypt_failed, ready, record)


async def resolve_effective_settings(pool: AsyncConnectionPool, settings: Settings) -> Settings:
    """Trả `Settings` (bản sao) với khoá từ DB nếu hợp lệ, không thì giữ nguyên env.

    Ticket 06 gọi hàm này trong lifespan trước khi dựng hai client OpenRouter;
    khi cả hai nguồn đều trống thì trả nguyên cấu hình hiện tại. Nên giữ
    `app.state.settings` gốc (chỉ truyền bản sao này vào client) để `env_fallback`
    ở GET vẫn phản ánh đúng `OPENROUTER_API_KEY` trong môi trường.
    """
    resolved = await resolve_openrouter_key(pool, settings)
    if resolved.source != "db" or resolved.plaintext is None:
        return settings
    return settings.model_copy(update={"openrouter_api_key": SecretStr(resolved.plaintext)})
