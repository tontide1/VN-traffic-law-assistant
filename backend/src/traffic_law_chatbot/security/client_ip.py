"""Xác định IP khách hàng tin cậy và băm HMAC-SHA256 có khoá (ADR-0008)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging

from fastapi import Request

from traffic_law_chatbot.config import Settings

LOGGER = logging.getLogger(__name__)
DEV_SETTINGS_KEY = "dev-insecure-client-ip"
_CLIENT_IP_DOMAIN = "client-ip:"
_warned_dev_key = False


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _trusted_proxy_ips(settings: Settings) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    addresses = (_parse_ip(item) for item in settings.trusted_proxy_ips_list)
    return {address for address in addresses if address is not None}


def resolve_client_ip(request: Request, settings: Settings) -> str:
    """Trả socket IP, hoặc `X-Real-IP` khi socket nằm trong `TRUSTED_PROXY_IPS`."""
    socket_host = request.client.host if request.client else ""
    socket_ip = _parse_ip(socket_host)
    if socket_ip is None:
        return socket_host
    if socket_ip in _trusted_proxy_ips(settings):
        forwarded = _parse_ip(request.headers.get("x-real-ip", ""))
        if forwarded is not None:
            return str(forwarded)
    return str(socket_ip)


def client_ip_hash(ip: str, settings: Settings) -> str:
    """HMAC ổn định theo `SETTINGS_KEY`; thiếu khoá (dev) dùng hằng có tên rõ."""
    key = settings.settings_key.get_secret_value() or DEV_SETTINGS_KEY
    message = f"{_CLIENT_IP_DOMAIN}{ip}".encode()
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def warn_if_dev_settings_key(settings: Settings) -> None:
    """Cảnh báo một lần khi dev thiếu `SETTINGS_KEY`; không bao giờ log giá trị khoá."""
    global _warned_dev_key
    if not settings.settings_key.get_secret_value() and not _warned_dev_key:
        _warned_dev_key = True
        LOGGER.warning("SETTINGS_KEY trống: dùng khoá dev cho client_ip_hash, không dùng cho production")
