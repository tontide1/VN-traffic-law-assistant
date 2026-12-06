"""Xác định IP khách hàng tin cậy và băm HMAC-SHA256 có khoá (ADR-0008)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import secrets

from fastapi import Request

from traffic_law_chatbot.config import Settings

LOGGER = logging.getLogger(__name__)
DEV_SETTINGS_KEY = "dev-insecure-client-ip"
CLIENT_IP_HASH_VERSION = "v1"
_CLIENT_IP_DOMAIN = "client-ip:"
_PROCESS_FALLBACK_KEY = secrets.token_hex(32)
_warned_settings_key = False


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _normalize_ip(value: str) -> str | None:
    """IPv4 giữ nguyên; IPv6 gom về /64 vì người dùng thường có cả dải /64."""
    address = _parse_ip(value)
    if address is None:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        network = ipaddress.ip_network(f"{address}/64", strict=False)
        return f"{network.network_address}/64"
    return str(address)


def _trusted_proxy_networks(settings: Settings) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in settings.trusted_proxy_ips_list:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            LOGGER.warning("TRUSTED_PROXY_IPS có mục không hợp lệ: %r", item)
    return tuple(networks)


def resolve_client_ip(request: Request, settings: Settings) -> str:
    """Trả socket IP đã chuẩn hoá, hoặc `X-Real-IP` khi socket nằm trong proxy tin cậy."""
    socket_host = request.client.host if request.client else ""
    socket_ip = _parse_ip(socket_host)
    if socket_ip is None:
        return socket_host
    if any(socket_ip in network for network in _trusted_proxy_networks(settings)):
        forwarded = _normalize_ip(request.headers.get("x-real-ip", ""))
        if forwarded is not None:
            return forwarded
    return _normalize_ip(str(socket_ip)) or str(socket_ip)


def _hash_key(settings: Settings) -> bytes:
    """Dẫn xuất subkey riêng cho client IP, tách khỏi khoá AEAD của Settings (P5)."""
    base = settings.settings_key.get_secret_value()
    if not base:
        # Production thiếu SETTINGS_KEY: dùng khoá ngẫu nhiên theo process thay vì hằng công khai.
        base = _PROCESS_FALLBACK_KEY if settings.cookie_secure else DEV_SETTINGS_KEY
    return hmac.new(base.encode("utf-8"), b"client-ip-hash/v1", hashlib.sha256).digest()


def client_ip_hash(ip: str, settings: Settings) -> str:
    """HMAC ổn định theo subkey; IPv6 gom /64 để đổi địa chỉ trong dải không bypass quota."""
    normalized = _normalize_ip(ip) or ip.strip()
    message = f"{_CLIENT_IP_DOMAIN}{normalized}".encode()
    digest = hmac.new(_hash_key(settings), message, hashlib.sha256).hexdigest()
    return f"{CLIENT_IP_HASH_VERSION}:{digest}"


def warn_if_dev_settings_key(settings: Settings) -> None:
    """Cảnh báo một lần khi thiếu `SETTINGS_KEY`; không bao giờ log giá trị khoá."""
    global _warned_settings_key
    if settings.settings_key.get_secret_value() or _warned_settings_key:
        return
    _warned_settings_key = True
    if settings.cookie_secure:
        LOGGER.error(
            "SETTINGS_KEY trống khi COOKIE_SECURE=true: dùng khoá ngẫu nhiên theo process "
            "cho client_ip_hash; quota guest sẽ reset khi restart"
        )
    else:
        LOGGER.warning("SETTINGS_KEY trống: dùng khoá dev cho client_ip_hash, không dùng cho production")
