"""Endpoint OAuth 2.1 Chặng 2: discovery metadata và Dynamic Client Registration."""

from __future__ import annotations

import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from traffic_law_chatbot.api.deps import get_client_ip_hash
from traffic_law_chatbot.db.oauth_clients import OAuthClientRepository
from traffic_law_chatbot.oauth.metadata import (
    AUTHORIZATION_SERVER_METADATA_PATH,
    MCP_OAUTH_SCOPE,
    OAUTH_GRANT_TYPES,
    OAUTH_REGISTRATION_PATH,
    OAUTH_RESPONSE_TYPES,
    PROTECTED_RESOURCE_METADATA_PATH,
    authorization_server_metadata,
    protected_resource_metadata,
)
from traffic_law_chatbot.oauth.registration import (
    MAX_OAUTH_CLIENTS_PER_IP,
    MAX_OAUTH_REGISTER_BODY_BYTES,
    OAUTH_REGISTER_IP_LIMIT,
    OAUTH_REGISTER_IP_WINDOW,
    OAUTH_UNUSED_CLIENT_TTL,
    OAuthRegistrationError,
    validate_registration_payload,
)
from traffic_law_chatbot.security.rate_limit import RateLimiter

router = APIRouter(tags=["oauth"])


class _BodyTooLarge(Exception):
    pass


def _error(status_code: int, error: str, description: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": error, "error_description": description})


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        try:
            declared = int(declared_length)
        except ValueError as exc:
            raise OAuthRegistrationError("invalid_client_metadata", "Content-Length không hợp lệ") from exc
        if declared > max_bytes:
            raise _BodyTooLarge
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


@router.get(PROTECTED_RESOURCE_METADATA_PATH, include_in_schema=False)
async def protected_resource_metadata_endpoint(request: Request) -> JSONResponse:
    return JSONResponse(protected_resource_metadata(request.app.state.settings))


@router.get(AUTHORIZATION_SERVER_METADATA_PATH, include_in_schema=False)
async def authorization_server_metadata_endpoint(request: Request) -> JSONResponse:
    return JSONResponse(authorization_server_metadata(request.app.state.settings))


@router.post(OAUTH_REGISTRATION_PATH, status_code=201, include_in_schema=False)
async def register_client(
    request: Request,
    ip_hash: Annotated[str, Depends(get_client_ip_hash)],
) -> JSONResponse:
    state = request.app.state
    settings = state.settings
    limiter: RateLimiter = state.rate_limiter
    if limiter.reserve(f"oauth-register-ip:{ip_hash}", OAUTH_REGISTER_IP_LIMIT, OAUTH_REGISTER_IP_WINDOW) is None:
        return _error(429, "rate_limited", "Quá nhiều yêu cầu đăng ký client, thử lại sau.")

    try:
        body = await _read_limited_body(request, MAX_OAUTH_REGISTER_BODY_BYTES)
    except _BodyTooLarge:
        return _error(413, "invalid_client_metadata", "Kích thước yêu cầu đăng ký vượt hạn mức.")
    except OAuthRegistrationError as exc:
        return _error(400, exc.code, str(exc))

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_client_metadata", "Nội dung đăng ký không phải JSON hợp lệ.")
    try:
        registration = validate_registration_payload(
            payload,
            allow_loopback_http=settings.mcp_oauth_allow_loopback_redirects,
        )
    except OAuthRegistrationError as exc:
        return _error(400, exc.code, str(exc))

    now = state.clock.now()
    repository: OAuthClientRepository = state.oauth_client_repository
    await repository.prune_unused_clients(now=now, older_than=OAUTH_UNUSED_CLIENT_TTL)
    if await repository.count_for_ip(ip_hash) >= MAX_OAUTH_CLIENTS_PER_IP:
        return _error(429, "rate_limited", "Vượt giới hạn số client của địa chỉ IP này.")
    client = await repository.create(
        client_id=secrets.token_urlsafe(24),
        client_name=registration.client_name,
        redirect_uris=registration.redirect_uris,
        token_endpoint_auth_method="none",
        client_ip_hash=ip_hash,
        created_at=now,
    )
    return JSONResponse(
        status_code=201,
        content={
            "client_id": client.client_id,
            "client_id_issued_at": int(client.created_at.timestamp()),
            "client_name": client.client_name,
            "redirect_uris": list(client.redirect_uris),
            "token_endpoint_auth_method": client.token_endpoint_auth_method,
            "grant_types": list(OAUTH_GRANT_TYPES),
            "response_types": list(OAUTH_RESPONSE_TYPES),
            "scope": MCP_OAUTH_SCOPE,
        },
    )
