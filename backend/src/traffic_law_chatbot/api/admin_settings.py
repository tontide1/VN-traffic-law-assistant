"""Cấu hình khoá OpenRouter cho quản trị `/api/admin/settings/*` (P5-04, spec §2.4).

Chỉ bản che của khoá được trả ra; khoá đầy đủ chỉ nằm trong DB dạng mã hoá
AES-256-GCM và trong bộ nhớ của hai client OpenRouter vừa dựng lại sau PUT.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, SecretStr

from traffic_law_chatbot.api.admin_deps import require_admin, require_admin_write
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.app_settings import (
    OPENROUTER_API_KEY_SETTING,
    AppSettingsRepository,
    resolve_openrouter_key,
)
from traffic_law_chatbot.providers.openrouter import OpenRouterDecisionClient, OpenRouterLLMClient
from traffic_law_chatbot.security.settings_crypto import SettingsKeyNotConfigured, mask_key, seal

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])

SUPER_ADMIN_REQUIRED_DETAIL = "Chỉ super_admin mới có quyền thay đổi khoá OpenRouter"
SETTINGS_NOT_READY_DETAIL = "Chưa cấu hình SETTINGS_KEY nên không thể lưu khoá OpenRouter."
SETTINGS_NOT_READY_REASON = "Thiếu SETTINGS_KEY nên chưa thể lưu khoá OpenRouter."
SETTINGS_NOT_READY_DECRYPT_REASON = "Thiếu SETTINGS_KEY nên không giải mã được khoá OpenRouter đã lưu."
DECRYPT_FAILED_REASON = "Không giải mã được khoá OpenRouter đã lưu; SETTINGS_KEY có thể đã thay đổi."
MIN_KEY_LENGTH = 20
INVALID_KEY_DETAIL = (
    "Khoá OpenRouter không hợp lệ: phải bắt đầu bằng sk-or-, dài ít nhất 20 ký tự, không chứa khoảng trắng."
)


class JevStatusOut(BaseModel):
    enabled: bool
    reason: str
    model: str
    warning: str | None


class KeyStatusOut(BaseModel):
    configured: bool
    masked: str | None
    source: Literal["db", "env"] | None
    version: int
    updated_at: datetime | None
    updated_by: str | None
    env_fallback: bool
    settings_ready: bool
    reason: str | None
    decrypt_failed: bool
    jev: JevStatusOut


class KeySavedOut(BaseModel):
    configured: bool
    masked: str
    version: int
    updated_at: datetime


class SaveKeyRequest(BaseModel):
    key: str


def _jev_status(settings: Settings, *, has_key: bool) -> JevStatusOut:
    enabled = settings.jev_enabled
    model = settings.jev_model
    reason = "đang bật theo cấu hình" if enabled else "đang tắt theo cấu hình"
    warning: str | None = None
    if enabled and not model:
        warning = "JEV đang bật nhưng chưa cấu hình JEV_MODEL."
    elif enabled and not has_key:
        warning = "JEV đang bật nhưng chưa có khoá OpenRouter."
    return JevStatusOut(enabled=enabled, reason=reason, model=model, warning=warning)


def _rebuild_openrouter_clients(request: Request, plaintext: str) -> None:
    """Dựng lại hai client với khoá mới, chỉ khi app tự tạo chúng (không thay client test tiêm)."""
    state = request.app.state
    http_client = getattr(state, "http_client", None)
    if http_client is None:
        return
    owns_llm = getattr(state, "owns_llm_client", None)
    if owns_llm is None:
        owns_llm = isinstance(getattr(state, "llm_client", None), OpenRouterLLMClient)
    owns_decision = getattr(state, "owns_decision_client", None)
    if owns_decision is None:
        owns_decision = isinstance(getattr(state, "decision_client", None), OpenRouterDecisionClient)
    if not owns_llm and not owns_decision:
        return
    effective = state.settings.model_copy(update={"openrouter_api_key": SecretStr(plaintext)})
    if owns_llm:
        state.llm_client = OpenRouterLLMClient(http_client, effective)
    if owns_decision:
        state.decision_client = OpenRouterDecisionClient(
            http_client,
            effective,
            state.pipeline,
            state.llm_client,
        )
    LOGGER.info("đã dựng lại client OpenRouter sau khi lưu khoá mới")


@router.get("/settings/openrouter-key", response_model=KeyStatusOut)
async def get_openrouter_key_status(
    request: Request,
    account: Annotated[Account, Depends(require_admin)],
) -> KeyStatusOut:
    state = request.app.state
    settings: Settings = state.settings
    resolved = await resolve_openrouter_key(state.db_pool, settings)
    record = resolved.record
    reason: str | None = None
    if not resolved.ready:
        reason = SETTINGS_NOT_READY_DECRYPT_REASON if record else SETTINGS_NOT_READY_REASON
    elif resolved.decrypt_failed:
        reason = DECRYPT_FAILED_REASON
    return KeyStatusOut(
        configured=resolved.plaintext is not None,
        masked=mask_key(resolved.plaintext) if resolved.plaintext else None,
        source=resolved.source,
        version=record.version if record else 0,
        updated_at=record.updated_at if record else None,
        updated_by=record.updated_by if record else None,
        env_fallback=bool(settings.openrouter_api_key.get_secret_value()),
        settings_ready=resolved.ready,
        reason=reason,
        decrypt_failed=resolved.decrypt_failed,
        jev=_jev_status(settings, has_key=resolved.plaintext is not None),
    )


@router.put("/settings/openrouter-key", response_model=KeySavedOut)
async def save_openrouter_key(
    payload: SaveKeyRequest,
    request: Request,
    account: Annotated[Account, Depends(require_admin_write)],
) -> KeySavedOut:
    # Xoay khoá OpenRouter là thao tác toàn cục: chỉ super_admin (spec §2.4, UI SettingsTab).
    if account.role != "super_admin":
        raise HTTPException(status_code=403, detail=SUPER_ADMIN_REQUIRED_DETAIL)
    state = request.app.state
    settings: Settings = state.settings
    if (
        len(payload.key) < MIN_KEY_LENGTH
        or not payload.key.startswith("sk-or-")
        or any(char.isspace() for char in payload.key)
    ):
        raise HTTPException(status_code=422, detail=INVALID_KEY_DETAIL)
    repository = AppSettingsRepository(state.db_pool)
    current = await repository.get(OPENROUTER_API_KEY_SETTING)
    version = (current.version + 1) if current else 1
    try:
        ciphertext, nonce = seal(payload.key, version, settings)
    except SettingsKeyNotConfigured:
        raise HTTPException(status_code=409, detail=SETTINGS_NOT_READY_DETAIL) from None
    saved = await repository.put(
        OPENROUTER_API_KEY_SETTING,
        ciphertext,
        nonce,
        version,
        account.email,
    )
    _rebuild_openrouter_clients(request, payload.key)
    return KeySavedOut(
        configured=True,
        masked=mask_key(payload.key),
        version=saved.version,
        updated_at=saved.updated_at,
    )
