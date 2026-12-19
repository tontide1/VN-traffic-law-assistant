"""Hợp đồng Chặng 2 T09: consent OAuth 2.1 qua ASGI thật, cookie phiên thật và PostgreSQL thật."""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.oauth_support import (
    DEFAULT_CLIENT_REDIRECT_URI,
    OAUTH_ISSUER,
    OAUTH_RESOURCE,
    OAUTH_TEST_ORIGIN,
    authorize_params,
    begin_authorization,
    consent_details,
    decide_consent,
    issue_authorization_code,
    login_oauth_account,
    make_oauth_app,
    oauth_client_rows,
    oauth_code_rows,
    oauth_consent_rows,
    oauth_grant_rows,
    oauth_http_client,
    pkce_pair,
    register_oauth_client,
    request_id_from_authorize_redirect,
)
from tests.support import FakeClock
from traffic_law_chatbot.oauth.consent import OAUTH_CODE_TTL, OAUTH_CONSENT_TTL, OAUTH_GRANT_TTL


def _start_consent(
    client: TestClient,
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_CLIENT_REDIRECT_URI,
    state: str = "state-1",
) -> tuple[str, str]:
    _, challenge = pkce_pair()
    params = authorize_params(
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        state=state,
    )
    response = begin_authorization(client, params)
    assert response.status_code == 302, response.text
    return request_id_from_authorize_redirect(response), challenge


def _prepare_consent(
    client: TestClient,
    *,
    client_id: str,
    redirect_uri: str = DEFAULT_CLIENT_REDIRECT_URI,
) -> tuple[str, str]:
    request_id, _ = _start_consent(client, client_id=client_id, redirect_uri=redirect_uri)
    details = consent_details(client, request_id)
    assert details.status_code == 200, details.text
    return request_id, details.json()["csrf_nonce"]


def test_authorize_redirects_to_consent_and_marks_dcr_client_used(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        assert oauth_client_rows(test_database_url)[0]["last_used_at"] is None
        _, challenge = pkce_pair()
        response = begin_authorization(
            client,
            authorize_params(client_id=client_id, code_challenge=challenge, state="state-a"),
        )
        assert response.status_code == 302
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["referrer-policy"] == "no-referrer"
        request_id = request_id_from_authorize_redirect(response)

        assert len(request_id) >= 32
        rows = oauth_consent_rows(test_database_url)
        assert len(rows) == 1
        row = rows[0]
        assert row["request_id_hash"] == hashlib.sha256(request_id.encode()).hexdigest()
        assert request_id != row["request_id_hash"]
        assert row["client_id"] == client_id
        assert row["redirect_uri"] == DEFAULT_CLIENT_REDIRECT_URI
        assert row["resource"] == OAUTH_RESOURCE
        assert row["scope"] == "mcp:read"
        assert row["code_challenge"] == challenge
        assert row["state"] == "state-a"
        assert row["csrf_nonce_hash"] is None
        assert row["account_id"] is None
        assert row["used_at"] is None
        assert row["expires_at"] == fake_clock.now() + OAUTH_CONSENT_TTL
        client_row = oauth_client_rows(test_database_url)[0]
        assert client_row["last_used_at"] == fake_clock.now()


def test_real_login_cookie_flow_allow_creates_30_day_grant_and_5_minute_single_use_code(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        token = login_oauth_account(client)
        assert token
        request_id, code_challenge = _start_consent(client, client_id=client_id, state="state-allow")

        # Trình duyệt gọi fetch GET có thể không gửi Origin: vẫn nhận cookie Secure qua HTTPS.
        details = consent_details(client, request_id)
        assert details.status_code == 200, details.text
        assert "no-store" in details.headers["cache-control"]
        assert details.headers["referrer-policy"] == "no-referrer"
        payload = details.json()
        assert set(payload) == {"client_name", "redirect_host", "scope", "csrf_nonce"}
        assert payload["client_name"] == "Ứng dụng thử nghiệm"
        assert payload["redirect_host"] == "client.example"
        assert payload["scope"] == "mcp:read"
        csrf_nonce = payload["csrf_nonce"]
        assert len(csrf_nonce) >= 32
        consent_row = oauth_consent_rows(test_database_url)[0]
        assert consent_row["csrf_nonce_hash"] == hashlib.sha256(csrf_nonce.encode()).hexdigest()
        assert csrf_nonce not in str(consent_row)
        assert consent_row["account_id"] is not None

        decided = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert decided.status_code == 200, decided.text
        assert "no-store" in decided.headers["cache-control"]
        assert decided.headers["referrer-policy"] == "no-referrer"
        redirect_url = decided.json()["redirect_url"]
        target = urlsplit(redirect_url)
        expected = urlsplit(DEFAULT_CLIENT_REDIRECT_URI)
        assert (target.scheme, target.netloc, target.path) == (
            expected.scheme,
            expected.netloc,
            expected.path,
        )
        query = parse_qs(target.query)
        assert query["state"] == ["state-allow"]
        assert query["iss"] == [OAUTH_ISSUER]
        assert "error" not in query
        code = query["code"][0]
        assert code

        grants = oauth_grant_rows(test_database_url)
        assert len(grants) == 1
        grant = grants[0]
        assert grant["account_id"] == consent_row["account_id"]
        assert grant["client_id"] == client_id
        assert grant["resource"] == OAUTH_RESOURCE
        assert grant["scope"] == "mcp:read"
        assert grant["created_at"] == fake_clock.now()
        assert grant["expires_at"] == fake_clock.now() + OAUTH_GRANT_TTL
        assert grant["revoked_at"] is None

        codes = oauth_code_rows(test_database_url)
        assert len(codes) == 1
        code_row = codes[0]
        assert code_row["code_hash"] == hashlib.sha256(code.encode()).hexdigest()
        assert code_row["code_hash"] != code
        assert code_row["grant_id"] == grant["id"]
        assert code_row["client_id"] == client_id
        assert code_row["account_id"] == grant["account_id"]
        assert code_row["redirect_uri"] == DEFAULT_CLIENT_REDIRECT_URI
        assert code_row["resource"] == OAUTH_RESOURCE
        assert code_row["scope"] == "mcp:read"
        assert code_row["code_challenge"] == code_challenge
        assert code_row["code_challenge_method"] == "S256"
        assert code_row["expires_at"] == fake_clock.now() + OAUTH_CODE_TTL
        assert code_row["used_at"] is None

        # Tiêu thụ một lần: gửi lặp bị 410 và không tạo thêm grant/code.
        replay = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert replay.status_code == 410
        assert "hết hạn" in replay.json()["detail"]
        assert len(oauth_grant_rows(test_database_url)) == 1
        assert len(oauth_code_rows(test_database_url)) == 1
        assert consent_details(client, request_id).status_code == 410


def test_deny_callback_returns_access_denied_with_state_and_iss_and_consumes_request(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client)
        request_id, _ = _prepare_consent(client, client_id=client_id)
        csrf_nonce = consent_details(client, request_id).json()["csrf_nonce"]
        denied = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "deny",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert denied.status_code == 200, denied.text
        query = parse_qs(urlsplit(denied.json()["redirect_url"]).query)
        assert query["error"] == ["access_denied"]
        assert query["state"] == ["state-1"]
        assert query["iss"] == [OAUTH_ISSUER]
        assert "code" not in query
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []
        assert oauth_consent_rows(test_database_url)[0]["used_at"] == fake_clock.now()

        # Đã tiêu thụ kể cả khi từ chối: không thể quay lại đồng ý.
        retry = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert retry.status_code == 410
        assert oauth_grant_rows(test_database_url) == []


@pytest.mark.parametrize(
    "override",
    [
        {"scope": "openid"},
        {"scope": "mcp:read mcp:write"},
    ],
)
def test_authorize_rejects_unsupported_scope_with_redirect_error(
    test_database_url: str,
    fake_clock: FakeClock,
    override: dict[str, str],
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        _, challenge = pkce_pair()
        params = authorize_params(client_id=client_id, code_challenge=challenge, state="state-scope")
        params.update(override)
        response = begin_authorization(client, params)
        assert response.status_code == 302
        query = parse_qs(urlsplit(response.headers["location"]).query)
        assert query["error"] == ["invalid_scope"]
        assert query["state"] == ["state-scope"]
        assert query["iss"] == [OAUTH_ISSUER]
        assert oauth_consent_rows(test_database_url) == []


@pytest.mark.parametrize(
    ("override", "expected_error"),
    [
        ({"resource": "https://evil.example/mcp"}, "invalid_target"),
        ({"resource": None}, "invalid_target"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge": "A" * 42}, "invalid_request"),
        ({"code_challenge": "A" * 44}, "invalid_request"),
        ({"code_challenge": "A" * 42 + "="}, "invalid_request"),
        ({"code_challenge": "A" * 42 + "+"}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
    ],
)
def test_authorize_rejects_wrong_resource_bad_pkce_or_response_type_with_iss_error_redirect(
    test_database_url: str,
    fake_clock: FakeClock,
    override: dict[str, str | None],
    expected_error: str,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        _, challenge = pkce_pair()
        params = authorize_params(client_id=client_id, code_challenge=challenge, state="state-err")
        params.update(override)
        response = begin_authorization(client, params)
        assert response.status_code == 302
        location = response.headers["location"]
        assert location.startswith(DEFAULT_CLIENT_REDIRECT_URI + "?")
        query = parse_qs(urlsplit(location).query)
        assert query["error"] == [expected_error]
        assert query["state"] == ["state-err"]
        assert query["iss"] == [OAUTH_ISSUER]
        assert "code" not in query
        assert oauth_consent_rows(test_database_url) == []


def test_authorize_rejects_bad_client_redirect_and_ambiguous_query_without_redirect(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        _, challenge = pkce_pair()
        base = authorize_params(client_id=client_id, code_challenge=challenge, state="s1")

        for params in (
            {**base, "client_id": "unknown-client"},
            {**base, "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI + "/extra"},
            {**base, "redirect_uri": DEFAULT_CLIENT_REDIRECT_URI + "?x=1"},
        ):
            response = begin_authorization(client, params)
            assert response.status_code == 400, response.text
            assert "location" not in response.headers
            assert response.json()["error"] == "invalid_request"

        encoded = urlencode(base)
        for raw_query in (
            f"{encoded}&{urlencode({'redirect_uri': DEFAULT_CLIENT_REDIRECT_URI})}",
            f"{encoded}&{urlencode({'state': 's2'})}",
            f"{encoded}&",
        ):
            response = client.get(f"/oauth/authorize?{raw_query}")
            assert response.status_code == 400, response.text
            assert "location" not in response.headers

        reserved_client = register_oauth_client(
            client,
            redirect_uris=("https://client.example/cb?code=fixed",),
        )
        reserved = begin_authorization(
            client,
            authorize_params(
                client_id=reserved_client,
                redirect_uri="https://client.example/cb?code=fixed",
                code_challenge=challenge,
            ),
        )
        assert reserved.status_code == 400
        assert "location" not in reserved.headers
        assert oauth_consent_rows(test_database_url) == []


def test_authorize_preserves_registered_callback_query_and_normalizes_default_scope(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        redirect_uri = "https://client.example/cb?tenant=abc"
        client_id = register_oauth_client(client, redirect_uris=(redirect_uri,))
        login_oauth_account(client)
        flow = issue_authorization_code(
            client,
            client_id=client_id,
            redirect_uri=redirect_uri,
            state="state-tenant",
            scope=None,
        )
        assert flow.scope == "mcp:read"
        assert flow.redirect_url.startswith(redirect_uri + "&")
        query = parse_qs(urlsplit(flow.redirect_url).query)
        assert query["tenant"] == ["abc"]
        assert query["state"] == ["state-tenant"]
        assert query["iss"] == [OAUTH_ISSUER]
        assert query["code"] == [flow.code]


def test_consent_get_requires_session_rejects_bad_origin_binds_account_and_rotates_nonce(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        request_id, _ = _start_consent(client, client_id=client_id)

        assert consent_details(client, request_id, headers={"Origin": "https://evil.example"}).status_code == 403
        anonymous = consent_details(client, request_id)
        assert anonymous.status_code == 401
        assert "no-store" in anonymous.headers["cache-control"]
        assert anonymous.headers["referrer-policy"] == "no-referrer"
        assert "csrf_nonce" not in anonymous.text
        row = oauth_consent_rows(test_database_url)[0]
        assert row["account_id"] is None
        assert row["csrf_nonce_hash"] is None

        victim_email = "victim@example.com"
        login_oauth_account(client, email=victim_email)

        bad_origin = consent_details(client, request_id, headers={"Origin": "https://evil.example"})
        assert bad_origin.status_code == 403
        assert bad_origin.json()["detail"] == "origin_khong_hop_le"
        assert oauth_consent_rows(test_database_url)[0]["csrf_nonce_hash"] is None

        no_origin = consent_details(client, request_id)
        assert no_origin.status_code == 200
        first_nonce = no_origin.json()["csrf_nonce"]
        row = oauth_consent_rows(test_database_url)[0]
        assert row["account_id"] is not None
        assert row["csrf_nonce_hash"] == hashlib.sha256(first_nonce.encode()).hexdigest()

        second = consent_details(client, request_id)
        assert second.status_code == 200
        second_nonce = second.json()["csrf_nonce"]
        assert second_nonce != first_nonce
        assert oauth_consent_rows(test_database_url)[0]["csrf_nonce_hash"] == hashlib.sha256(
            second_nonce.encode()
        ).hexdigest()

        stale = decide_consent(
            client,
            request_id,
            first_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert stale.status_code == 403
        assert oauth_consent_rows(test_database_url)[0]["used_at"] is None

        # Cùng tài khoản nhưng phiên đăng nhập khác cũng không tiếp tục được giao dịch đã ràng buộc.
        client.post("/api/auth/logout", headers={"Origin": OAUTH_TEST_ORIGIN})
        login_oauth_account(client, email=victim_email, register=False)
        assert consent_details(client, request_id).status_code == 403

        # Tài khoản khác không thể tiếp tục giao dịch đã gắn tài khoản nạn nhân.
        login_oauth_account(client, email="other@example.com")
        foreign = consent_details(client, request_id)
        assert foreign.status_code == 403
        foreign_post = decide_consent(
            client,
            request_id,
            second_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert foreign_post.status_code == 403
        assert oauth_consent_rows(test_database_url)[0]["used_at"] is None
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []


def test_consent_decision_rejects_missing_origin_bad_nonce_and_invalid_body_without_consuming(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client)
        request_id, csrf_nonce = _prepare_consent(client, client_id=client_id)

        session = client.cookies.get("tlc_session")
        no_origin = client.post(
            "/oauth/authorize",
            json={"request_id": request_id, "csrf_nonce": csrf_nonce, "decision": "allow"},
        )
        assert no_origin.status_code == 403
        bad_origin = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": "https://evil.example"},
        )
        assert bad_origin.status_code == 403
        wrong_nonce = decide_consent(
            client,
            request_id,
            "sai-nonce",
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert wrong_nonce.status_code == 403
        assert oauth_consent_rows(test_database_url)[0]["used_at"] is None

        for body in (
            b"{not json",
            b"[]",
            b'{"request_id": "a", "request_id": "b", "csrf_nonce": "n", "decision": "allow"}',
            b'{"request_id": "a", "csrf_nonce": "n", "decision": "maybe"}',
            b'{"request_id": "a", "csrf_nonce": "n", "decision": "allow", "redirect_uri": "https://evil.example"}',
        ):
            response = client.post(
                "/oauth/authorize",
                content=body,
                headers={
                    "Origin": OAUTH_TEST_ORIGIN,
                    "Content-Type": "application/json",
                    "Cookie": f"tlc_session={session}",
                },
            )
            assert response.status_code == 400, response.text
        assert oauth_consent_rows(test_database_url)[0]["used_at"] is None

        allowed = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert allowed.status_code == 200
        assert len(oauth_grant_rows(test_database_url)) == 1


def test_expired_consent_returns_410_and_never_issues_grant_or_code(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client)
        request_id, csrf_nonce = _prepare_consent(client, client_id=client_id)
        fake_clock.advance(seconds=int(OAUTH_CONSENT_TTL.total_seconds()) + 1)

        assert consent_details(client, request_id).status_code == 410
        expired = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert expired.status_code == 410
        assert "hết hạn" in expired.json()["detail"]
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []


def test_consent_decision_rejects_locked_account_and_revoked_session(
    test_database_url: str,
    fake_clock: FakeClock,
) -> None:
    app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(app) as client:
        client_id = register_oauth_client(client)
        login_oauth_account(client, email="locked@example.com")
        request_id, csrf_nonce = _prepare_consent(client, client_id=client_id)
        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE accounts SET locked = true WHERE email = 'locked@example.com'")
            conn.commit()
        locked = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert locked.status_code == 403
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []

    second_app = make_oauth_app(test_database_url, clock=fake_clock)
    with oauth_http_client(second_app) as client:
        login_oauth_account(client, email="session@example.com")
        client_id = oauth_client_rows(test_database_url)[0]["client_id"]
        request_id, csrf_nonce = _prepare_consent(client, client_id=client_id)
        with psycopg.connect(test_database_url) as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = now() "
                "WHERE account_id = (SELECT id FROM accounts WHERE email = 'session@example.com')"
            )
            conn.commit()
        revoked = decide_consent(
            client,
            request_id,
            csrf_nonce,
            "allow",
            headers={"Origin": OAUTH_TEST_ORIGIN},
        )
        assert revoked.status_code == 401
        assert oauth_grant_rows(test_database_url) == []
        assert oauth_code_rows(test_database_url) == []
