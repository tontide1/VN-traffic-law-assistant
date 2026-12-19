#!/usr/bin/env python3
"""Smoke HTTPS OAuth 2.1 + MCP qua Nginx thật cho T13.

Client độc lập (chỉ thư viện chuẩn) đi trọn luồng từ discovery → DCR → đăng nhập → consent
trên Chat SPA `/mcp-consent` → đổi code PKCE → gọi đủ 4 công cụ MCP → xoay refresh token →
liệt kê Kết nối OAuth MCP → thu hồi grant → xác nhận token bị từ chối. Chạy được với staging
HTTPS công khai (CA hệ thống hoặc `--ca-cert`) và với stack TLS tự ký cục bộ.

Bằng chứng ghi ra report JSON đã che dữ liệu nhạy cảm: không lưu token, authorization code,
refresh token, cookie phiên, request_id, csrf_nonce, PKCE verifier, client_id hay mật khẩu.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import ssl
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

SCOPE = "mcp:read"
PROTOCOL_VERSION = "2025-11-25"
EXPECTED_TOOLS = {"list_documents", "get_document", "lookup_legal_address", "search_traffic_law"}
NORMAL_SEARCH_QUERY = "mức phạt không đội mũ bảo hiểm xe máy"
REPEALED_ADDRESS = "55/VBHN-VPQH@2026-03-23 Điều 62 Khoản 7"
ARTICLE_SAMPLE_DOC = "168/2024/NĐ-CP"
FORM_HEADERS = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}


class Failure(RuntimeError):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


@dataclass
class HttpResponse:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    def values(self, name: str) -> list[str]:
        return [value for key, value in self.headers if key.lower() == name.lower()]

    def header(self, name: str) -> str | None:
        values = self.values(name)
        return values[0] if values else None

    def header_tokens(self, name: str) -> set[str]:
        tokens: set[str] = set()
        for value in self.values(name):
            for part in value.split(","):
                tokens.add(part.strip().lower())
        return tokens

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class HttpsClient:
    """Client HTTPS tối giản: không tự redirect, tin đúng CA chỉ định (nếu có)."""

    def __init__(self, base_url: str, origin: str, ca_cert: Path | None) -> None:
        parts = urlsplit(base_url)
        check(parts.scheme == "https", "base-url phải là https")
        check(not parts.username and not parts.password, "base-url không được chứa userinfo")
        check(parts.path in ("", "/"), "base-url phải là origin, không kèm đường dẫn")
        check(not parts.query and not parts.fragment, "base-url không được có query/fragment")
        self.host = parts.hostname or ""
        self.port = parts.port or 443
        self.base_url = f"{parts.scheme}://{parts.netloc}"
        check(origin.rstrip("/") == self.base_url, "origin phải trùng origin của base-url")
        self.origin = self.base_url
        self.context = ssl.create_default_context(cafile=str(ca_cert)) if ca_cert else ssl.create_default_context()

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        request_headers = dict(headers or {})
        payload = body
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=timeout)
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            return HttpResponse(response.status, list(response.getheaders()), data)
        finally:
            connection.close()


class McpClient:
    """Client JSON-RPC Streamable HTTP stateless với Bearer token OAuth."""

    def __init__(self, client: HttpsClient, access_token: str) -> None:
        self.client = client
        self.access_token = access_token

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.access_token}",
        }

    def rpc(self, method: str, params: dict[str, Any] | None = None, *, notification: bool = False) -> HttpResponse:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            body["id"] = 1
        if params is not None:
            body["params"] = params
        return self.client.request("POST", "/mcp", headers=self._headers(), json_body=body)

    def initialize(self) -> HttpResponse:
        return self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "t13-oauth-smoke", "version": "1.0"},
            },
        )

    def initialized_notification(self) -> HttpResponse:
        return self.rpc("notifications/initialized", notification=True)

    def list_tools(self) -> HttpResponse:
        return self.rpc("tools/list")

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> HttpResponse:
        return self.rpc("tools/call", {"name": name, "arguments": arguments or {}})


class Harness:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.client = HttpsClient(args.base_url, args.origin or args.base_url, Path(args.ca_cert) if args.ca_cert else None)
        self.base_url = self.client.base_url
        self.origin = self.client.origin
        self.email = (args.email or os.environ.get("T13_SMOKE_EMAIL", "")).strip()
        self.password = self._read_password(args.password_file)
        check(bool(self.email), "thiếu email tài khoản thử nghiệm (--email hoặc T13_SMOKE_EMAIL)")
        check(bool(self.password), "thiếu mật khẩu tài khoản thử nghiệm (--password-file hoặc T13_SMOKE_PASSWORD)")
        self.client_name = f"{args.client_name} {secrets.token_hex(3)}"
        self.redirect_uri = args.redirect_uri
        self.report: dict[str, Any] = {
            "started_at": datetime.now(UTC).isoformat(),
            "base_url": self.base_url,
            "scope": SCOPE,
            "environment": {
                "client": "Python standard library độc lập (TLS CA hệ thống hoặc --ca-cert)",
                "proxy": "HTTPS ingress (Nginx thật/staging hoặc TLS cục bộ)",
                "evidence": "đã che token/code/cookie/request_id/csrf_nonce/verifier/email/grant_id",
            },
            "steps": {},
            "checks": [],
            "failures": [],
            "passed": False,
        }
        self._sensitive: set[str] = {self.password, self.email}
        self.request_id = ""
        self.csrf_nonce = ""
        self.state = ""
        self.code_verifier = ""
        self.client_id = ""
        self.code = ""
        self.session_cookie = ""
        self.access_token = ""
        self.refresh_token = ""
        self.grant_id = ""
        self.endpoints: dict[str, str] = {}
        self.resource = ""
        self.resource_metadata_url = ""
        self._started = time.monotonic()

    @staticmethod
    def _read_password(path: str | None) -> str:
        if path:
            password = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
            return password
        return os.environ.get("T13_SMOKE_PASSWORD", "")

    def secret(self, value: str) -> str:
        if value:
            self._sensitive.add(value)
        return value

    def redact(self, text: str) -> str:
        for value in sorted(self._sensitive, key=len, reverse=True):
            if value and value in text:
                text = text.replace(value, "[redacted]")
        return text

    def note(self, name: str, **data: Any) -> None:
        self.report["steps"][name] = data
        self.report["checks"].append(name)
        print(f"PASS  {name}: {json.dumps(data, ensure_ascii=False)}", flush=True)

    def fail(self, name: str, exc: BaseException) -> None:
        message = self.redact(f"{name}: {exc}")
        self.report["failures"].append(message)
        print(f"FAIL  {message}", file=sys.stderr, flush=True)

    # -- assertions dùng chung ------------------------------------------------

    @staticmethod
    def expect_json(response: HttpResponse, label: str, *, expected_status: int | tuple[int, ...] = 200) -> dict[str, Any]:
        allowed = (expected_status,) if isinstance(expected_status, int) else expected_status
        check(response.status in allowed, f"{label}: HTTP {response.status} (mong đợi {allowed})")
        try:
            payload = response.json()
        except (UnicodeDecodeError, ValueError):
            raise Failure(f"{label}: response không phải JSON hợp lệ") from None
        check(isinstance(payload, dict), f"{label}: JSON phải là object")
        return payload

    def assert_security_headers(self, response: HttpResponse, label: str, *, referrer_policy: str | None = None) -> None:
        for name in ("x-content-type-options", "x-frame-options"):
            check(bool(response.header(name)), f"{label}: thiếu security header {name}")
        raw_referrer = response.header("referrer-policy")
        check(bool(raw_referrer), f"{label}: thiếu Referrer-Policy")
        if referrer_policy is not None:
            check(
                referrer_policy in response.header_tokens("referrer-policy"),
                f"{label}: Referrer-Policy phải là {referrer_policy}",
            )

    def assert_oauth_headers(self, response: HttpResponse, label: str) -> None:
        self.assert_security_headers(response, label, referrer_policy="no-referrer")
        check("no-store" in response.header_tokens("cache-control"), f"{label}: thiếu Cache-Control: no-store")

    def assert_mcp_headers(self, response: HttpResponse, label: str) -> None:
        self.assert_security_headers(response, label)
        # T07 kiểm trực tiếp tại Nginx; Cloudflare loại header này trên đường ra.
        buffering = response.header("x-accel-buffering")
        check(buffering in (None, "no"), f"{label}: X-Accel-Buffering phải là no nếu có")
        if response.status == 200:
            media_type = (response.header("content-type") or "").partition(";")[0].strip().lower()
            check(media_type == "application/json", f"{label}: cần Content-Type application/json")

    @staticmethod
    def endpoint_path(url: Any, base_url: str, label: str) -> str:
        check(isinstance(url, str) and url.startswith("https://"), f"{label}: endpoint phải là HTTPS tuyệt đối")
        parts = urlsplit(url)
        base_parts = urlsplit(base_url)
        check(parts.scheme == "https" and parts.netloc == base_parts.netloc, f"{label}: endpoint phải cùng origin")
        check(not parts.query and not parts.fragment, f"{label}: endpoint không được có query/fragment")
        check(parts.path.startswith("/oauth/"), f"{label}: endpoint phải dưới /oauth/ để qua proxy")
        return parts.path

    @staticmethod
    def extract_session_cookie(response: HttpResponse) -> tuple[str, set[str]]:
        for raw in response.values("set-cookie"):
            parts = [part.strip() for part in raw.split(";")]
            name_value = parts[0] if parts else ""
            if name_value.startswith("tlc_session="):
                attributes = {part.lower() for part in parts[1:]}
                return name_value, attributes
        return "", set()

    def expect_bearer_challenge(self, response: HttpResponse, label: str) -> None:
        challenge = " ".join(response.values("www-authenticate")).lower()
        check("bearer" in challenge, f"{label}: thiếu WWW-Authenticate Bearer")
        check("resource_metadata" in challenge and self.resource_metadata_url in challenge, f"{label}: thiếu resource_metadata tuyệt đối")

    # -- các bước smoke -------------------------------------------------------

    def check_discovery(self) -> None:
        resource_url = f"{self.base_url}/.well-known/oauth-protected-resource"
        response = self.client.request("GET", "/.well-known/oauth-protected-resource", headers={"Accept": "application/json"})
        self.assert_oauth_headers(response, "GET /.well-known/oauth-protected-resource")
        payload = self.expect_json(response, "GET /.well-known/oauth-protected-resource")
        expected_resource = f"{self.base_url}/mcp"
        check(payload.get("resource") == expected_resource, "protected-resource metadata: resource phải là <origin>/mcp")
        servers = payload.get("authorization_servers")
        check(isinstance(servers, list) and self.base_url in servers, "protected-resource metadata: authorization_servers phải chứa issuer HTTPS origin")
        self.resource = expected_resource
        self.resource_metadata_url = resource_url

        response = self.client.request("GET", "/.well-known/oauth-authorization-server", headers={"Accept": "application/json"})
        self.assert_oauth_headers(response, "GET /.well-known/oauth-authorization-server")
        metadata = self.expect_json(response, "GET /.well-known/oauth-authorization-server")
        check(metadata.get("issuer") == self.base_url, "authorization-server metadata: issuer phải là HTTPS origin")
        for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
            self.endpoints[key] = self.endpoint_path(metadata.get(key), self.base_url, f"metadata {key}")
        check("S256" in (metadata.get("code_challenge_methods_supported") or []), "metadata thiếu PKCE S256")
        check("none" in (metadata.get("token_endpoint_auth_methods_supported") or []), "metadata thiếu token_endpoint_auth_methods_supported none")
        check(SCOPE in (metadata.get("scopes_supported") or []), "metadata scopes_supported thiếu mcp:read")
        grant_types = set(metadata.get("grant_types_supported") or [])
        check({"authorization_code", "refresh_token"} <= grant_types, "metadata grant_types_supported thiếu authorization_code/refresh_token")
        check(metadata.get("client_id_metadata_document_supported") is not True, "metadata không được quảng bá CIMD")
        self.note("discovery", resource_path="/mcp", issuer_https_origin=True, pkce_s256=True, scope=SCOPE)

    def check_unauthenticated_mcp(self) -> None:
        response = self.client.request(
            "POST",
            "/mcp",
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
            json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        check(response.status == 401, f"POST /mcp thiếu token phải 401, nhận HTTP {response.status}")
        self.expect_bearer_challenge(response, "POST /mcp thiếu token")
        check(response.header("location") is None, "POST /mcp không được chuyển hướng")
        self.assert_mcp_headers(response, "POST /mcp thiếu token")
        self.note("unauthenticated_mcp", status=401, bearer_resource_metadata=True, no_redirect=True)

    def register_client(self) -> None:
        response = self.client.request(
            "POST",
            self.endpoints["registration_endpoint"],
            headers={"Accept": "application/json"},
            json_body={
                "client_name": self.client_name,
                "redirect_uris": [self.redirect_uri],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        self.assert_oauth_headers(response, "POST /oauth/register")
        payload = self.expect_json(response, "POST /oauth/register", expected_status=(200, 201))
        client_id = payload.get("client_id")
        check(isinstance(client_id, str) and bool(client_id), "POST /oauth/register: thiếu client_id")
        self.client_id = self.secret(client_id)
        redirect_uris = payload.get("redirect_uris")
        check(isinstance(redirect_uris, list) and self.redirect_uri in redirect_uris, "POST /oauth/register: redirect_uris không khớp")
        check(payload.get("token_endpoint_auth_method") == "none", "POST /oauth/register: token_endpoint_auth_method phải là none")
        self.note("dynamic_client_registration", status=response.status, public_client_none=True, redirect_uri_https=True)

    def login(self) -> None:
        if self.args.register:
            response = self.client.request(
                "POST",
                "/api/auth/register",
                headers={"Origin": self.origin},
                json_body={"email": self.email, "password": self.password},
            )
            check(response.status in (200, 201, 409), f"POST /api/auth/register: HTTP {response.status}")
        response = self.client.request(
            "POST",
            "/api/auth/login",
            headers={"Origin": self.origin},
            json_body={"email": self.email, "password": self.password},
        )
        check(response.status == 200, f"POST /api/auth/login: HTTP {response.status}")
        cookie, attributes = self.extract_session_cookie(response)
        check(bool(cookie), "POST /api/auth/login: không trả cookie tlc_session")
        check("secure" in attributes, "cookie phiên tlc_session thiếu thuộc tính Secure")
        self.session_cookie = self.secret(cookie)
        self.note("login", status=200, session_cookie=True, cookie_secure=True)

    def start_authorization(self) -> None:
        self.state = self.secret(secrets.token_urlsafe(24))
        self.code_verifier = self.secret(secrets.token_urlsafe(48))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.code_verifier.encode("utf-8")).digest()).decode("ascii").rstrip("=")
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": SCOPE,
            "state": self.state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": self.resource,
        }
        response = self.client.request(
            "GET",
            f"{self.endpoints['authorization_endpoint']}?{urlencode(params)}",
            headers={"Accept": "text/html,application/xhtml+xml", "Cookie": self.session_cookie},
        )
        self.assert_oauth_headers(response, "GET /oauth/authorize")
        check(response.status in (302, 303, 307), f"GET /oauth/authorize phải chuyển hướng, nhận HTTP {response.status}")
        location = response.header("location")
        check(bool(location), "GET /oauth/authorize thiếu Location")
        target = urlsplit(urljoin(f"{self.base_url}/", location or ""))
        base_parts = urlsplit(self.base_url)
        check(target.scheme == "https" and target.netloc == base_parts.netloc, "GET /oauth/authorize phải chuyển hướng nội bộ")
        check(target.path == "/mcp-consent", "GET /oauth/authorize phải chuyển tới /mcp-consent")
        request_ids = parse_qs(target.query).get("request_id") or []
        check(len(request_ids) == 1 and bool(request_ids[0].strip()), "chuyển hướng /mcp-consent thiếu request_id")
        self.request_id = self.secret(request_ids[0].strip())
        self.consent_path = f"{target.path}?{target.query}"
        self.note("authorize_redirect", status=response.status, redirect_path="/mcp-consent", request_id_present=True)

    def check_consent_spa(self) -> None:
        response = self.client.request("GET", self.consent_path, headers={"Accept": "text/html"})
        self.assert_oauth_headers(response, "GET /mcp-consent")
        check(response.status == 200, f"GET /mcp-consent phải 200, nhận HTTP {response.status}")
        content_type = (response.header("content-type") or "").lower()
        check("text/html" in content_type, "GET /mcp-consent phải trả text/html")
        body = response.body.decode("utf-8", errors="replace")
        check('id="root"' in body, "GET /mcp-consent phải trả index.html của Chat SPA")
        self.note("consent_spa", status=200, content_type="text/html", cache_no_store=True, referrer_no_referrer=True)

    def check_consent_requires_session(self) -> None:
        query = urlencode({"request_id": self.request_id})
        response = self.client.request("GET", f"/oauth/consent?{query}", headers={"Accept": "application/json"})
        self.assert_oauth_headers(response, "GET /oauth/consent thiếu phiên")
        check(response.status in (401, 403), f"GET /oauth/consent thiếu phiên phải 401/403, nhận HTTP {response.status}")
        check(b"csrf_nonce" not in response.body, "GET /oauth/consent thiếu phiên không được lộ csrf_nonce")

    def fetch_consent(self) -> None:
        query = urlencode({"request_id": self.request_id})
        response = self.client.request(
            "GET",
            f"/oauth/consent?{query}",
            headers={"Accept": "application/json", "Cookie": self.session_cookie, "Origin": self.origin},
        )
        self.assert_oauth_headers(response, "GET /oauth/consent")
        payload = self.expect_json(response, "GET /oauth/consent")
        check(payload.get("client_name") == self.client_name, "GET /oauth/consent: client_name lệch")
        expected_redirect = urlsplit(self.redirect_uri)
        expected_hosts = {expected_redirect.hostname or "", expected_redirect.netloc}
        check(payload.get("redirect_host") in expected_hosts, "GET /oauth/consent: redirect_host phải là miền callback")
        scope = str(payload.get("scope", ""))
        check(SCOPE in scope.split(), "GET /oauth/consent: scope phải chứa mcp:read")
        csrf_nonce = payload.get("csrf_nonce")
        check(isinstance(csrf_nonce, str) and bool(csrf_nonce.strip()), "GET /oauth/consent: thiếu csrf_nonce")
        self.csrf_nonce = self.secret(csrf_nonce.strip())
        self.note("consent_details", status=200, client_name_escaped=True, redirect_host_matches=True, scope=SCOPE, csrf_nonce_present=True)

    def approve_consent(self) -> None:
        response = self.client.request(
            "POST",
            self.endpoints["authorization_endpoint"],
            headers={"Accept": "application/json", "Cookie": self.session_cookie, "Origin": self.origin},
            json_body={"request_id": self.request_id, "csrf_nonce": self.csrf_nonce, "decision": "allow"},
        )
        self.assert_oauth_headers(response, "POST /oauth/authorize")
        payload = self.expect_json(response, "POST /oauth/authorize")
        redirect_url = payload.get("redirect_url")
        check(isinstance(redirect_url, str) and bool(redirect_url), "POST /oauth/authorize: thiếu redirect_url")
        target = urlsplit(redirect_url)
        expected = urlsplit(self.redirect_uri)
        check(target.scheme == "https" and target.netloc == expected.netloc and target.path == expected.path, "redirect_url không khớp redirect_uri đã đăng ký")
        query = parse_qs(target.query)
        check(query.get("state") == [self.state], "redirect_url phải trả nguyên state")
        check("error" not in query, "redirect_url không được có error khi decision=allow")
        codes = query.get("code") or []
        check(len(codes) == 1 and bool(codes[0].strip()), "redirect_url thiếu authorization code")
        self.code = self.secret(codes[0].strip())
        self.note("consent_allow", status=200, redirect_uri_exact=True, state_echoed=True, authorization_code=True)

    def token_request(self, params: dict[str, str], label: str) -> dict[str, Any]:
        response = self.client.request(
            "POST",
            self.endpoints["token_endpoint"],
            headers=FORM_HEADERS,
            body=urlencode(params).encode("utf-8"),
        )
        self.assert_oauth_headers(response, label)
        return self.expect_json(response, label)

    def validate_token_payload(self, payload: dict[str, Any], label: str) -> None:
        access_token = payload.get("access_token")
        refresh_token = payload.get("refresh_token")
        check(isinstance(access_token, str) and bool(access_token.strip()), f"{label}: thiếu access_token")
        check(isinstance(refresh_token, str) and bool(refresh_token.strip()), f"{label}: thiếu refresh_token")
        check(str(payload.get("token_type", "")).lower() == "bearer", f"{label}: token_type phải là Bearer")
        expires_in = payload.get("expires_in")
        check(isinstance(expires_in, int) and not isinstance(expires_in, bool) and expires_in > 0, f"{label}: expires_in không hợp lệ")
        scope = payload.get("scope")
        if scope is not None:
            check(SCOPE in str(scope).split(), f"{label}: scope phải chứa mcp:read")

    def exchange_code(self) -> None:
        payload = self.token_request(
            {
                "grant_type": "authorization_code",
                "code": self.code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "code_verifier": self.code_verifier,
                "resource": self.resource,
            },
            "POST token (authorization_code)",
        )
        self.validate_token_payload(payload, "POST token (authorization_code)")
        self.access_token = self.secret(str(payload["access_token"]))
        self.refresh_token = self.secret(str(payload["refresh_token"]))
        self.note("token_exchange", status=200, access_token_issued=True, refresh_token_issued=True, expires_in=payload["expires_in"])

    def run_mcp(self, access_token: str, *, prefix: str) -> None:
        mcp = McpClient(self.client, access_token)
        if prefix == "mcp":
            get_response = self.client.request(
                "GET",
                "/mcp",
                headers={"Accept": "text/event-stream", "Authorization": f"Bearer {access_token}"},
            )
            check(get_response.status == 405, f"GET /mcp phải 405, nhận HTTP {get_response.status}")
            check(get_response.header("location") is None, "GET /mcp không được chuyển hướng")
            check((get_response.header("allow") or "").upper() == "POST", "GET /mcp thiếu Allow: POST")
            self.assert_mcp_headers(get_response, "GET /mcp")

        initialized = mcp.initialize()
        self.assert_mcp_headers(initialized, f"{prefix}: POST /mcp initialize")
        payload = self.expect_json(initialized, f"{prefix}: POST /mcp initialize")
        check(initialized.header("mcp-session-id") is None, f"{prefix}: stateless không được trả mcp-session-id")
        result = payload.get("result")
        check(isinstance(result, dict) and result.get("protocolVersion") == PROTOCOL_VERSION, f"{prefix}: protocolVersion lệch")

        if prefix == "mcp":
            notification = mcp.initialized_notification()
            check(notification.status == 202 and notification.body == b"", "notifications/initialized phải 202 rỗng")

            listed = mcp.list_tools()
            self.assert_mcp_headers(listed, "POST /mcp tools/list")
            listed_payload = self.expect_json(listed, "POST /mcp tools/list")
            tools_list = (listed_payload.get("result") or {}).get("tools") or []
            tools = {tool.get("name"): tool for tool in tools_list if isinstance(tool, dict)}
            check(set(tools) == EXPECTED_TOOLS, "tools/list phải trả đúng 4 công cụ")
            for name, tool in tools.items():
                annotations = tool.get("annotations") or {}
                check(annotations.get("readOnlyHint") is True, f"{name}: readOnlyHint phải true")
                check(annotations.get("destructiveHint") is False, f"{name}: destructiveHint phải false")

            calls: list[tuple[str, dict[str, Any]]] = [
                ("list_documents", {}),
                ("search_traffic_law", {"query": NORMAL_SEARCH_QUERY, "limit": 2}),
                ("lookup_legal_address", {"address": REPEALED_ADDRESS}),
                ("get_document", {"doc_id": ARTICLE_SAMPLE_DOC, "article": "Điều 6", "limit": 2}),
            ]
            tool_calls: dict[str, bool] = {}
            for name, arguments in calls:
                response = mcp.call_tool(name, arguments)
                self.assert_mcp_headers(response, f"POST /mcp tools/call {name}")
                call_payload = self.expect_json(response, f"POST /mcp tools/call {name}")
                result = call_payload.get("result")
                check(isinstance(result, dict), f"{name}: thiếu result")
                check(result.get("isError") is False, f"{name}: isError=True")
                check(isinstance(result.get("structuredContent"), dict), f"{name}: thiếu structuredContent")
                tool_calls[name] = True
            self.note(
                "mcp_tools",
                get_mcp=405,
                x_accel_buffering=initialized.header("x-accel-buffering"),
                initialize_protocol=PROTOCOL_VERSION,
                notification_status=202,
                tools=sorted(tools),
                tool_calls=tool_calls,
            )
        else:
            self.note(prefix, access_token_status=200, protocol_ok=True)

    def refresh_tokens(self) -> None:
        previous_access = self.access_token
        previous_refresh = self.refresh_token
        payload = self.token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
                "resource": self.resource,
            },
            "POST token (refresh_token)",
        )
        self.validate_token_payload(payload, "POST token (refresh_token)")
        new_access = self.secret(str(payload["access_token"]))
        new_refresh = self.secret(str(payload["refresh_token"]))
        check(new_access != previous_access, "refresh phải xoay access token")
        check(new_refresh != previous_refresh, "refresh phải xoay refresh token")
        self.access_token = new_access
        self.refresh_token = new_refresh
        self.run_mcp(self.access_token, prefix="refresh_validation")
        self.note("token_refresh", status=200, access_rotated=True, refresh_rotated=True, new_access_valid=True)

    def list_connections(self) -> None:
        response = self.client.request(
            "GET",
            "/oauth/account/connections",
            headers={"Accept": "application/json", "Cookie": self.session_cookie, "Origin": self.origin},
        )
        self.assert_oauth_headers(response, "GET /oauth/account/connections")
        payload = self.expect_json(response, "GET /oauth/account/connections")
        connections = payload.get("connections")
        check(isinstance(connections, list), "GET /oauth/account/connections: thiếu mảng connections")
        matches = [item for item in connections if isinstance(item, dict) and item.get("client_name") == self.client_name]
        check(len(matches) == 1, f"GET /oauth/account/connections: phải thấy đúng 1 kết nối của client vừa tạo, nhận {len(matches)}")
        connection = matches[0]
        for field in ("grant_id", "client_name", "created_at", "expires_at", "last_used_at"):
            check(field in connection, f"GET /oauth/account/connections: thiếu trường {field}")
        grant_id = connection.get("grant_id")
        check(isinstance(grant_id, str) and bool(grant_id.strip()), "GET /oauth/account/connections: grant_id rỗng")
        for field in ("created_at", "expires_at"):
            check(isinstance(connection.get(field), str) and bool(connection.get(field)), f"GET /oauth/account/connections: {field} không hợp lệ")
        check(connection.get("last_used_at") is None or isinstance(connection.get("last_used_at"), str), "GET /oauth/account/connections: last_used_at không hợp lệ")
        self.grant_id = self.secret(grant_id.strip())
        self.note("connections_list", status=200, matching_connections=1, fields_present=True)

    def check_account_rejects_bearer(self) -> None:
        response = self.client.request(
            "GET",
            "/oauth/account/connections",
            headers={"Accept": "application/json", "Authorization": f"Bearer {self.access_token}"},
        )
        self.assert_oauth_headers(response, "GET /oauth/account/connections với Bearer MCP")
        check(response.status in (401, 403), f"GET /oauth/account/connections phải từ chối Bearer MCP, nhận HTTP {response.status}")
        self.note("account_rejects_mcp_bearer", status=response.status)

    def revoke_connection(self) -> None:
        path = f"/oauth/account/connections/{quote(self.grant_id, safe='')}"
        response = self.client.request(
            "DELETE",
            path,
            headers={"Cookie": self.session_cookie, "Origin": self.origin},
        )
        self.assert_oauth_headers(response, "DELETE /oauth/account/connections/{grant_id}")
        check(response.status == 204, f"DELETE /oauth/account/connections/{{grant_id}} phải 204, nhận HTTP {response.status}")
        check(response.body == b"", "DELETE connection 204 phải có body rỗng")
        self.note("connection_revoked", status=204, empty_body=True)

    def verify_revocation(self) -> None:
        mcp = McpClient(self.client, self.access_token)
        initialized = mcp.initialize()
        check(initialized.status == 401, f"POST /mcp sau thu hồi phải 401, nhận HTTP {initialized.status}")
        self.expect_bearer_challenge(initialized, "POST /mcp sau thu hồi")
        self.assert_mcp_headers(initialized, "POST /mcp sau thu hồi")

        refresh_response = self.client.request(
            "POST",
            self.endpoints["token_endpoint"],
            headers=FORM_HEADERS,
            body=urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": self.refresh_token,
                    "client_id": self.client_id,
                    "resource": self.resource,
                }
            ).encode("utf-8"),
        )
        self.assert_oauth_headers(refresh_response, "POST token (refresh sau thu hồi)")
        check(
            refresh_response.status in (400, 401),
            f"refresh sau thu hồi phải bị từ chối (400/401), nhận HTTP {refresh_response.status}",
        )
        try:
            error_payload = refresh_response.json()
        except (UnicodeDecodeError, ValueError):
            error_payload = {}
        check(
            not (isinstance(error_payload, dict) and error_payload.get("access_token")),
            "refresh sau thu hồi không được trả access_token",
        )

        response = self.client.request(
            "GET",
            "/oauth/account/connections",
            headers={"Accept": "application/json", "Cookie": self.session_cookie, "Origin": self.origin},
        )
        self.assert_oauth_headers(response, "GET /oauth/account/connections sau thu hồi")
        payload = self.expect_json(response, "GET /oauth/account/connections sau thu hồi")
        remaining = payload.get("connections") or []
        check(
            not any(isinstance(item, dict) and item.get("grant_id") == self.grant_id for item in remaining),
            "grant đã thu hồi vẫn còn trong danh sách kết nối",
        )
        self.note(
            "revocation_verified",
            mcp_after_revoke=401,
            bearer_resource_metadata=True,
            refresh_status=refresh_response.status,
            connection_removed=True,
        )

    def run(self) -> None:
        self.check_discovery()
        self.check_unauthenticated_mcp()
        self.register_client()
        self.login()
        self.start_authorization()
        self.check_consent_spa()
        self.check_consent_requires_session()
        self.fetch_consent()
        self.approve_consent()
        self.exchange_code()
        self.run_mcp(self.access_token, prefix="mcp")
        self.refresh_tokens()
        self.list_connections()
        self.check_account_rejects_bearer()
        self.revoke_connection()
        self.verify_revocation()

    def finish(self) -> int:
        self.report["finished_at"] = datetime.now(UTC).isoformat()
        self.report["elapsed_ms"] = round((time.monotonic() - self._started) * 1000, 1)
        self.report["passed"] = not self.report["failures"]
        report_path = Path(self.args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"REPORT {report_path}", flush=True)
        if self.report["failures"]:
            print(f"{len(self.report['failures'])} kiểm tra THẤT BẠI:", file=sys.stderr)
            for failure in self.report["failures"]:
                print(f"  - {failure}", file=sys.stderr)
            return 1
        print("Tất cả kiểm tra T13 HTTPS smoke PASS", flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="HTTPS origin công khai, vd https://mcp.example.vn")
    parser.add_argument("--origin", help="Origin gửi kèm POST/DELETE; mặc định bằng base-url")
    parser.add_argument("--ca-cert", help="CA tin cậy thay cho CA hệ thống (dùng cho TLS tự ký cục bộ)")
    parser.add_argument("--email", help="Email tài khoản thử nghiệm (hoặc env T13_SMOKE_EMAIL)")
    parser.add_argument("--password-file", help="Tệp chứa mật khẩu (hoặc env T13_SMOKE_PASSWORD)")
    parser.add_argument("--register", action="store_true", help="Đăng ký tài khoản trước khi đăng nhập (chỉ stack cô lập)")
    parser.add_argument("--client-name", default="T13 Smoke Client", help="Tên client tự khai ở DCR")
    parser.add_argument("--redirect-uri", default="https://smoke-client.example/callback", help="Callback HTTPS chính xác đăng ký ở DCR")
    parser.add_argument("--report", required=True, help="Đường dẫn report JSON đã che dữ liệu nhạy cảm")
    args = parser.parse_args(argv)
    try:
        harness = Harness(args)
    except BaseException as exc:
        print(f"FAIL  khởi tạo: {exc}", file=sys.stderr)
        return 1
    try:
        harness.run()
    except BaseException as exc:
        harness.fail("unexpected", exc)
    return harness.finish()


if __name__ == "__main__":
    raise SystemExit(main())
