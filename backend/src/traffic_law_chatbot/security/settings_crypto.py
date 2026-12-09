"""Mã hoá khoá OpenRouter lưu trong DB bằng AES-256-GCM (P5-04, spec §2.4).

Khoá 32 byte suy từ `SETTINGS_KEY` qua SHA-256; nonce 12 byte ngẫu nhiên mỗi lần
mã hoá; AAD gắn `version` để ciphertext không thể tráo sang phiên bản khác.
Module không log plaintext/nonce/ciphertext ở bất kỳ đâu.
"""

from __future__ import annotations

import hashlib
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from traffic_law_chatbot.config import Settings

OPENROUTER_KEY_AAD_PREFIX = "openrouter_api_key"
NONCE_BYTES = 12


class SettingsKeyNotConfigured(Exception):
    """`SETTINGS_KEY` trống nên không mã hoá được; tầng API đổi thành 409."""


def settings_ready(settings: Settings) -> bool:
    return bool(settings.settings_key.get_secret_value())


def _derive_key(settings: Settings) -> bytes:
    raw = settings.settings_key.get_secret_value()
    if not raw:
        raise SettingsKeyNotConfigured("SETTINGS_KEY chưa được cấu hình")
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _aad(version: int) -> bytes:
    return f"{OPENROUTER_KEY_AAD_PREFIX}:v{version}".encode()


def seal(plaintext: str, version: int, settings: Settings) -> tuple[bytes, bytes]:
    """Mã hoá khoá OpenRouter -> `(ciphertext, nonce)`; thiếu `SETTINGS_KEY` thì raise."""
    nonce = secrets.token_bytes(NONCE_BYTES)
    ciphertext = AESGCM(_derive_key(settings)).encrypt(nonce, plaintext.encode("utf-8"), _aad(version))
    return ciphertext, nonce


def open_(ciphertext: bytes, nonce: bytes, version: int, settings: Settings) -> str | None:
    """Giải mã khoá đã lưu; tag sai/khoá xoay/khoá không phải UTF-8 -> `None`."""
    try:
        plaintext = AESGCM(_derive_key(settings)).decrypt(nonce, ciphertext, _aad(version))
    except InvalidTag:
        return None
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        return None


def mask_key(plaintext: str) -> str:
    """Bản che duy nhất được trả ra ngoài: 6 ký tự đầu + `…` + 4 ký tự cuối."""
    if len(plaintext) < 12:
        return "***"
    return f"{plaintext[:6]}…{plaintext[-4:]}"
