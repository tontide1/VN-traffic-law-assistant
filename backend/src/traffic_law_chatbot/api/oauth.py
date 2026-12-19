"""Endpoint OAuth 2.1 Chặng 2: discovery, DCR và luồng consent."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from traffic_law_chatbot.api.deps import (
    ACCOUNT_LOCKED_DETAIL,
    enforce_origin,
    enforce_origin_if_present,
    get_client_ip_hash,
    get_optional_account,
    require_account,
)
from traffic_law_chatbot.db.accounts import Account
from traffic_law_chatbot.db.oauth_clients import OAuthClientRepository
from traffic_law_chatbot.db.oauth_consent import (
    ConsentAccountUnavailable,
    ConsentClientUnavailable,
    ConsentRequestForbidden,
    ConsentRequestUnavailable,
    OAuthConsentRepository,
)
from traffic_law_chatbot.oauth.consent import (
    MAX_OAUTH_CONSENT_BODY_BYTES,
    MAX_OAUTH_REQUEST_ID_CHARS,
    OAUTH_CODE_TTL,
    OAUTH_CONSENT_LANDING_PATH,
    OAUTH_CONSENT_PATH,
    OAUTH_CONSENT_TTL,
    OAUTH_GRANT_TTL,
    OAuthAuthorizeError,
    OAuthConsentBodyError,
    build_callback_url,
    ensure_callback_query_unambiguous,
    generate_oauth_token,
    hash_oauth_secret,
    parse_consent_decision_body,
    parse_strict_query,
    redirect_host,
    validate_authorize_params,
    validate_state,
)
from traffic_law_chatbot.oauth.metadata import (
    AUTHORIZATION_SERVER_METADATA_PATH,
    MCP_OAUTH_SCOPE,
    OAUTH_AUTHORIZATION_PATH,
    OAUTH_GRANT_TYPES,
    OAUTH_REGISTRATION_PATH,
    OAUTH_RESPONSE_TYPES,
    OAUTH_TOKEN_PATH,
    PROTECTED_RESOURCE_METADATA_PATH,
    authorization_server_metadata,
    issuer_url,
    protected_resource_metadata,
    resource_url,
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
from traffic_law_chatbot.oauth.tokens import (
    MAX_OAUTH_TOKEN_BODY_BYTES,
    MAX_OAUTH_TOKEN_PARAM_CHARS,
    OAUTH_TOKEN_GRANT_TYPES,
    OAuthTokenError,
    OAuthTokenPair,
    parse_token_form,
)
from traffic_law_chatbot.security.rate_limit import RateLimiter

CONSENT_EXPIRED_DETAIL = "Yêu cầu uỷ quyền đã hết hạn"
CONSENT_DECISION_EXPIRED_DETAIL = "Yêu cầu đã hết hạn hoặc đã được xử lý"
CONSENT_FORBIDDEN_DETAIL = "Không thể tiếp tục yêu cầu uỷ quyền này"
OAUTH_AUTHORIZE_IP_LIMIT = 30
OAUTH_AUTHORIZE_IP_WINDOW = OAUTH_CONSENT_TTL
OAUTH_TOKEN_IP_LIMIT = 120
OAUTH_TOKEN_IP_WINDOW = timedelta(minutes=1)

router = APIRouter(tags=["oauth"])

OAUTH_RESPONSE_HEADER_PREFIXES = ("/oauth/", "/.well-known/")


class OAuthResponseHeadersMiddleware:
    """Gắn no-store/no-referrer cho mọi phản hồi OAuth, kể cả lỗi từ dependency."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith(OAUTH_RESPONSE_HEADER_PREFIXES):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _BodyTooLarge(Exception):
    pass


async def _require_consent_account(request: Request) -> Account:
    # Kiểm Origin trước rồi mới xác thực phiên để Origin sai luôn bị từ chối bằng 403.
    enforce_origin_if_present(request)
    return await require_account(request, await get_optional_account(request))


async def _require_decision_account(request: Request) -> Account:
    enforce_origin(request)
    return await require_account(request, await get_optional_account(request))


def _oauth_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
    }


def _error(status_code: int, error: str, description: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "error_description": description},
        headers=_oauth_headers(),
    )


def _detail_error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail}, headers=_oauth_headers())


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
    client = await repository.create_within_ip_cap(
        client_id=secrets.token_urlsafe(24),
        client_name=registration.client_name,
        redirect_uris=registration.redirect_uris,
        token_endpoint_auth_method="none",
        client_ip_hash=ip_hash,
        now=now,
        max_clients_per_ip=MAX_OAUTH_CLIENTS_PER_IP,
        prune_older_than=OAUTH_UNUSED_CLIENT_TTL,
    )
    if client is None:
        return _error(429, "rate_limited", "Vượt giới hạn số client của địa chỉ IP này.")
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
        headers=_oauth_headers(),
    )


@router.get(OAUTH_AUTHORIZATION_PATH, include_in_schema=False, dependencies=[Depends(enforce_origin_if_present)])
async def authorize(
    request: Request,
    ip_hash: Annotated[str, Depends(get_client_ip_hash)],
) -> Response:
    state = request.app.state
    settings = state.settings
    limiter: RateLimiter = state.rate_limiter
    if limiter.reserve(f"oauth-authorize-ip:{ip_hash}", OAUTH_AUTHORIZE_IP_LIMIT, OAUTH_AUTHORIZE_IP_WINDOW) is None:
        return _error(429, "rate_limited", "Quá nhiều yêu cầu uỷ quyền, thử lại sau.")
    try:
        params = parse_strict_query(request.url.query)
    except OAuthAuthorizeError as exc:
        return _error(400, exc.error, exc.description)
    client_id = params.get("client_id", "")
    redirect_uri = params.get("redirect_uri", "")
    if not client_id or not redirect_uri:
        return _error(400, "invalid_request", "Thiếu client_id hoặc redirect_uri")
    clients: OAuthClientRepository = state.oauth_client_repository
    client = await clients.get(client_id)
    if client is None or redirect_uri not in client.redirect_uris:
        # URI sai thì tuyệt đối không redirect về phía client.
        return _error(400, "invalid_request", "client_id hoặc redirect_uri không hợp lệ")
    try:
        ensure_callback_query_unambiguous(redirect_uri)
        safe_state = validate_state(params.get("state"))
    except OAuthAuthorizeError as exc:
        return _error(400, exc.error, exc.description)
    try:
        authorize_params = validate_authorize_params(params, settings=settings)
    except OAuthAuthorizeError as exc:
        try:
            location = build_callback_url(
                redirect_uri,
                issuer=issuer_url(settings),
                state=safe_state,
                error=exc.error,
            )
        except OAuthAuthorizeError as build_exc:
            return _error(400, build_exc.error, build_exc.description)
        return RedirectResponse(location, status_code=302, headers=_oauth_headers())

    now = state.clock.now()
    request_id = generate_oauth_token()
    repository: OAuthConsentRepository = state.oauth_consent_repository
    try:
        await repository.create(
            request_id_hash=hash_oauth_secret(request_id),
            client_id=authorize_params.client_id,
            redirect_uri=authorize_params.redirect_uri,
            resource=authorize_params.resource,
            scope=authorize_params.scope,
            code_challenge=authorize_params.code_challenge,
            state=authorize_params.state,
            created_at=now,
            expires_at=now + OAUTH_CONSENT_TTL,
        )
    except ConsentClientUnavailable:
        return _error(400, "invalid_request", "client_id hoặc redirect_uri không hợp lệ")
    location = f"{OAUTH_CONSENT_LANDING_PATH}?{urlencode({'request_id': request_id})}"
    return RedirectResponse(location, status_code=302, headers=_oauth_headers())


@router.get(OAUTH_CONSENT_PATH, include_in_schema=False)
async def consent_details(
    request: Request,
    account: Annotated[Account, Depends(_require_consent_account)],
) -> JSONResponse:
    state = request.app.state
    try:
        params = parse_strict_query(request.url.query)
    except OAuthAuthorizeError as exc:
        return _detail_error(400, str(exc))
    request_id = params.get("request_id", "")
    if not request_id or len(request_id) > MAX_OAUTH_REQUEST_ID_CHARS:
        return _detail_error(400, "Thiếu hoặc sai request_id")
    nonce = generate_oauth_token()
    repository: OAuthConsentRepository = state.oauth_consent_repository
    try:
        consent = await repository.bind_account_and_issue_nonce(
            request_id_hash=hash_oauth_secret(request_id),
            account_id=account.id,
            session_id=request.state.session_id,
            nonce_hash=hash_oauth_secret(nonce),
            now=state.clock.now(),
        )
    except ConsentAccountUnavailable:
        return _detail_error(403, ACCOUNT_LOCKED_DETAIL)
    except ConsentRequestUnavailable:
        return _detail_error(410, CONSENT_EXPIRED_DETAIL)
    except ConsentRequestForbidden:
        return _detail_error(403, CONSENT_FORBIDDEN_DETAIL)
    client = await state.oauth_client_repository.get(consent.client_id)
    if client is None:
        return _detail_error(410, CONSENT_EXPIRED_DETAIL)
    return JSONResponse(
        content={
            "client_name": client.client_name,
            "redirect_host": redirect_host(consent.redirect_uri),
            "scope": consent.scope,
            "csrf_nonce": nonce,
        },
        headers=_oauth_headers(),
    )


@router.post(OAUTH_AUTHORIZATION_PATH, include_in_schema=False)
async def authorize_decision(
    request: Request,
    account: Annotated[Account, Depends(_require_decision_account)],
) -> JSONResponse:
    state = request.app.state
    try:
        body = await _read_limited_body(request, MAX_OAUTH_CONSENT_BODY_BYTES)
    except _BodyTooLarge:
        return _detail_error(413, "Kích thước yêu cầu vượt hạn mức")
    except OAuthRegistrationError as exc:
        return _detail_error(400, str(exc))
    try:
        decision = parse_consent_decision_body(body)
    except OAuthConsentBodyError as exc:
        return _detail_error(400, str(exc))

    now = state.clock.now()
    code = generate_oauth_token() if decision.decision == "allow" else None
    repository: OAuthConsentRepository = state.oauth_consent_repository
    try:
        result = await repository.consume_decision(
            request_id_hash=hash_oauth_secret(decision.request_id),
            account_id=account.id,
            session_id=request.state.session_id,
            nonce_hash=hash_oauth_secret(decision.csrf_nonce),
            decision=decision.decision,
            now=now,
            grant_expires_at=now + OAUTH_GRANT_TTL,
            code_hash=hash_oauth_secret(code) if code is not None else "",
            code_expires_at=now + OAUTH_CODE_TTL,
        )
    except ConsentAccountUnavailable:
        return _detail_error(403, ACCOUNT_LOCKED_DETAIL)
    except ConsentRequestUnavailable:
        return _detail_error(410, CONSENT_DECISION_EXPIRED_DETAIL)
    except ConsentRequestForbidden:
        return _detail_error(403, CONSENT_FORBIDDEN_DETAIL)

    redirect_url = build_callback_url(
        result.request.redirect_uri,
        issuer=issuer_url(state.settings),
        state=result.request.state,
        error="access_denied" if code is None else None,
        code=code,
    )
    return JSONResponse(content={"redirect_url": redirect_url}, headers=_oauth_headers())


def _token_payload(pair: OAuthTokenPair) -> dict[str, object]:
    return {
        "access_token": pair.access_token,
        "token_type": pair.token_type,
        "expires_in": pair.expires_in,
        "refresh_token": pair.refresh_token,
        "scope": pair.scope,
    }


def _require_token_param(params: dict[str, str], name: str) -> str:
    value = params.get(name, "")
    if not value or len(value) > MAX_OAUTH_TOKEN_PARAM_CHARS:
        raise OAuthTokenError("invalid_request", f"Thiếu hoặc sai tham số {name}")
    return value


@router.post(OAUTH_TOKEN_PATH, include_in_schema=False)
async def token_endpoint(
    request: Request,
    ip_hash: Annotated[str, Depends(get_client_ip_hash)],
) -> JSONResponse:
    state = request.app.state
    limiter: RateLimiter = state.rate_limiter
    if limiter.reserve(f"oauth-token-ip:{ip_hash}", OAUTH_TOKEN_IP_LIMIT, OAUTH_TOKEN_IP_WINDOW) is None:
        return _error(429, "rate_limited", "Quá nhiều yêu cầu cấp token, thử lại sau.")
    settings = state.settings
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return _error(400, "invalid_request", "Token endpoint chỉ nhận application/x-www-form-urlencoded")
    try:
        body = await _read_limited_body(request, MAX_OAUTH_TOKEN_BODY_BYTES)
    except _BodyTooLarge:
        return _error(413, "invalid_request", "Kích thước yêu cầu token vượt hạn mức")
    except OAuthRegistrationError as exc:
        return _error(400, "invalid_request", str(exc))
    try:
        params = parse_token_form(body)
        grant_type = _require_token_param(params, "grant_type")
        if grant_type not in OAUTH_TOKEN_GRANT_TYPES:
            return _error(400, "unsupported_grant_type", "grant_type không được hỗ trợ")
        client_id = _require_token_param(params, "client_id")
        resource = params.get("resource", "")
        if len(resource) > MAX_OAUTH_TOKEN_PARAM_CHARS:
            raise OAuthTokenError("invalid_target", "resource quá dài")
        scope = params.get("scope")
        if scope is not None and len(scope) > MAX_OAUTH_TOKEN_PARAM_CHARS:
            raise OAuthTokenError("invalid_scope", "scope quá dài")
        repository = state.oauth_token_repository
        now = state.clock.now()
        expected_resource = resource_url(settings)
        if grant_type == "authorization_code":
            code = _require_token_param(params, "code")
            redirect_uri = _require_token_param(params, "redirect_uri")
            code_verifier = _require_token_param(params, "code_verifier")
            pair = await repository.exchange_authorization_code(
                code=code,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
                resource=resource,
                scope=scope,
                now=now,
                expected_resource=expected_resource,
            )
        else:
            refresh_token = _require_token_param(params, "refresh_token")
            pair = await repository.rotate_refresh_token(
                refresh_token=refresh_token,
                client_id=client_id,
                resource=resource,
                scope=scope,
                now=now,
                expected_resource=expected_resource,
            )
    except OAuthTokenError as exc:
        return _error(400, exc.error, exc.description)
    return JSONResponse(content=_token_payload(pair), headers=_oauth_headers())
