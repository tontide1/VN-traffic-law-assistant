"""Migration Alembic: chu trình upgrade → downgrade → upgrade và các bất biến DDL."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from psycopg import Connection

from tests.support import DatabaseNotConfigured, alembic_config, resolve_test_database

EXPECTED_TABLES = {
    "accounts",
    "amendment_links",
    "budget_days",
    "budget_reservations",
    "chunks",
    "citation_reports",
    "conversations",
    "copilot_approved_excerpts",
    "copilot_approval_evidences",
    "copilot_approvals",
    "copilot_budget_months",
    "copilot_budget_reservations",
    "copilot_cases",
    "copilot_evidences",
    "copilot_feedback_resolutions",
    "copilot_run_events",
    "copilot_run_steps",
    "copilot_runs",
    "corpus_meta",
    "doc_aliases",
    "documents",
    "feedback",
    "future_effectivity",
    "mcp_calls",
    "oauth_clients",
    "oauth_codes",
    "oauth_consent_requests",
    "oauth_grants",
    "oauth_tokens",
    "provisions",
    "relations",
    "repeal_spans",
    "sessions",
    "settings",
    "traces",
    "turns",
}


def _tables(conn: Connection) -> set[str]:
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    return {row[0] for row in rows}


def _extension_names(conn: Connection) -> set[str]:
    rows = conn.execute("SELECT extname FROM pg_extension").fetchall()
    return {row[0] for row in rows}


def _unique_constraints(conn: Connection, table: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'u'",
        (table,),
    ).fetchall()
    return dict(rows)


def test_migrations_round_trip(migration_database_url: str) -> None:
    config = alembic_config(migration_database_url)

    command.upgrade(config, "head")
    with psycopg.connect(migration_database_url) as conn:
        assert _tables(conn) >= EXPECTED_TABLES
        assert {"vector", "unaccent", "pg_trgm"} <= _extension_names(conn)
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert version == "0016"
        embedding_type = conn.execute(
            """
            SELECT format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'
            """
        ).fetchone()[0]
        assert embedding_type == "vector(1024)"
        indexes = dict(conn.execute("SELECT indexname, indexdef FROM pg_indexes").fetchall())
        assert "gin_trgm_ops" in indexes["chunks_text_trgm_idx"]
        assert "gin_trgm_ops" in indexes["traces_question_trgm_idx"]
        assert "gin_trgm_ops" in indexes["turns_question_trgm_idx"]
        assert "gin_trgm_ops" in indexes["turns_answer_trgm_idx"]
        # 0007: nhật ký Lượt gọi MCP tách khỏi traces (ADR-0011).
        mcp_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'mcp_calls'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert mcp_columns >= {
            "id",
            "created_at",
            "principal_kind",
            "account_id",
            "client_ip_hash",
            "tool_name",
            "rerank_used",
            "degraded",
            "cost_usd",
            "latency_ms",
            "status",
            "error_code",
        }
        assert conn.execute(
            """
            SELECT format_type(atttypid, atttypmod) FROM pg_attribute
            WHERE attrelid = 'mcp_calls'::regclass AND attname = 'cost_usd'
            """
        ).fetchone()[0] == "numeric(12,6)"
        assert "(account_id, created_at)" in indexes["mcp_calls_account_created_idx"]
        assert "(client_ip_hash, created_at)" in indexes["mcp_calls_ip_created_idx"]
        mcp_fks = [
            row[0]
            for row in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'mcp_calls'::regclass AND contype = 'f'"
            ).fetchall()
        ]
        assert any("REFERENCES accounts(id) ON DELETE SET NULL" in item for item in mcp_fks)
        # 0008: khoản đặt giữ dùng chung sổ có đúng một chủ (trace chat hoặc mcp_call).
        reservation_columns = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT attname, attnotnull FROM pg_attribute "
                "WHERE attrelid = 'budget_reservations'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert reservation_columns["trace_id"] is False
        assert reservation_columns["mcp_call_id"] is False
        reservation_uniques = _unique_constraints(conn, "budget_reservations")
        assert reservation_uniques["budget_reservations_trace_id_key"] == "UNIQUE (trace_id)"
        assert reservation_uniques["budget_reservations_mcp_call_id_key"] == "UNIQUE (mcp_call_id)"
        reservation_checks = [
            row[0]
            for row in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'budget_reservations'::regclass AND contype = 'c'"
            ).fetchall()
        ]
        assert any(
            "trace_id IS NOT NULL" in item and "mcp_call_id IS NOT NULL" in item for item in reservation_checks
        )
        reservation_fks = [
            row[0]
            for row in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'budget_reservations'::regclass AND contype = 'f'"
            ).fetchall()
        ]
        assert any("REFERENCES mcp_calls(id)" in item for item in reservation_fks)
        # 0009: client OAuth đăng ký động (DCR) cho Remote MCP Server.
        oauth_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'oauth_clients'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert oauth_columns >= {
            "client_id",
            "client_name",
            "redirect_uris",
            "token_endpoint_auth_method",
            "created_at",
            "client_ip_hash",
            "last_used_at",
        }
        assert conn.execute(
            """
            SELECT format_type(atttypid, atttypmod) FROM pg_attribute
            WHERE attrelid = 'oauth_clients'::regclass AND attname = 'redirect_uris'
            """
        ).fetchone()[0] == "text[]"
        assert "oauth_clients_ip_created_idx" in indexes
        assert "last_used_at IS NULL" in indexes["oauth_clients_unused_idx"]
        # 0010: consent, grant 30 ngày và authorization code cho luồng uỷ quyền OAuth.
        grant_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'oauth_grants'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert grant_columns >= {
            "id",
            "account_id",
            "client_id",
            "resource",
            "scope",
            "created_at",
            "expires_at",
            "revoked_at",
            "last_used_at",
        }
        consent_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute "
                "WHERE attrelid = 'oauth_consent_requests'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert consent_columns >= {
            "request_id_hash",
            "client_id",
            "redirect_uri",
            "resource",
            "scope",
            "code_challenge",
            "state",
            "csrf_nonce_hash",
            "account_id",
            "session_id",
            "expires_at",
            "used_at",
        }
        code_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'oauth_codes'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert code_columns >= {
            "code_hash",
            "grant_id",
            "client_id",
            "account_id",
            "redirect_uri",
            "resource",
            "scope",
            "code_challenge",
            "code_challenge_method",
            "expires_at",
            "used_at",
        }
        code_pks = [
            row[0]
            for row in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'oauth_codes'::regclass AND contype = 'p'"
            ).fetchall()
        ]
        assert code_pks == ["PRIMARY KEY (code_hash)"]
        # 0011: thế hệ access/refresh token OAuth gắn grant, lưu hash SHA-256 duy nhất.
        token_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'oauth_tokens'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert token_columns >= {
            "id",
            "grant_id",
            "access_token_hash",
            "refresh_token_hash",
            "access_expires_at",
            "used_at",
            "revoked_at",
            "created_at",
        }
        token_uniques = _unique_constraints(conn, "oauth_tokens")
        assert token_uniques["oauth_tokens_access_token_hash_key"] == "UNIQUE (access_token_hash)"
        assert token_uniques["oauth_tokens_refresh_token_hash_key"] == "UNIQUE (refresh_token_hash)"
        token_fks = [
            row[0]
            for row in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'oauth_tokens'::regclass AND contype = 'f'"
            ).fetchall()
        ]
        assert any("REFERENCES oauth_grants(id) ON DELETE CASCADE" in item for item in token_fks)
        assert "oauth_tokens_grant_idx" in indexes
        assert "oauth_grants_account_idx" in indexes
        assert "oauth_codes_grant_idx" in indexes
        assert "oauth_consent_requests_account_idx" in indexes
        # 0012: tuỳ chọn Jev rerank MCP theo từng tài khoản, mặc định tắt.
        account_flag = conn.execute(
            """
            SELECT a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
            FROM pg_attribute AS a
            LEFT JOIN pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = 'accounts'::regclass AND a.attname = 'mcp_rerank_enabled'
            """
        ).fetchone()
        assert account_flag == (True, "false")
        # 0005: tìm kiếm câu trả lời + quyết toán chi phí thật (idempotent sau dọn mồ côi).
        turn_columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'turns'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert "answer_text" in turn_columns
        actual_type = conn.execute(
            """
            SELECT format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = 'budget_reservations'::regclass AND attname = 'actual_usd'
            """
        ).fetchone()[0]
        assert actual_type == "numeric(12,6)"
        # 0004: 33 cạnh `via` phân giải ra nhiều chunk nên khoá cũ bị thay bằng khoá 3 cột.
        links = _unique_constraints(conn, "amendment_links")
        assert "amendment_links_chunk_id_source_id_key" not in links
        assert links["amendment_links_chunk_source_resolved_key"] == (
            "UNIQUE NULLS NOT DISTINCT (chunk_id, source_id, resolved_chunk_id)"
        )
        spans = _unique_constraints(conn, "repeal_spans")
        assert "repeal_spans_chunk_prov_span_kind_key" in spans
        assert spans["repeal_spans_chunk_prov_span_kind_key"] == (
            "UNIQUE NULLS NOT DISTINCT (chunk_id, provision_id, span, kind)"
        )

    command.downgrade(config, "base")
    with psycopg.connect(migration_database_url) as conn:
        remaining = _tables(conn)
        assert not (EXPECTED_TABLES & remaining)
        assert not ({"vector", "unaccent", "pg_trgm"} & _extension_names(conn))

    command.upgrade(config, "head")
    with psycopg.connect(migration_database_url) as conn:
        assert _tables(conn) >= EXPECTED_TABLES


def test_fold_vietnamese_and_trigram_search(migration_database_url: str) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT fold_vietnamese('Đường bộ')").fetchone()[0] == "duong bo"
        assert conn.execute("SELECT fold_vietnamese('NỒNG ĐỘ CỒN')").fetchone()[0] == "nong do con"
        similarity = conn.execute(
            "SELECT similarity(fold_vietnamese('Đường bộ'), fold_vietnamese('duong bo'))"
        ).fetchone()[0]
        assert similarity == 1.0


def test_write_constraints_reject_invalid_status(migration_database_url: str) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        conn.execute(
            """
            INSERT INTO documents (doc_id, number, type, kind, label, status)
            VALUES ('probe/2026', 'probe/2026', 'luat', 'Luật', 'Luật probe', 'in-force')
            """
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, header, body, text, n_tokens,
                                    status, embedding)
                VALUES ('probe/2026:Điều1', 'probe/2026:Điều1', 'probe/2026', 'article', 'h', 'b', 'b', 1,
                        'bi_bai_bo', %s::vector)
                """,
                ("[" + ",".join(["0"] * 1024) + "]",),
            )
        conn.rollback()


def test_mcp_calls_write_constraints_reject_invalid_principal_and_status(migration_database_url: str) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, tool_name, status) "
                "VALUES ('oauth', 'list_documents', 'running')"
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, tool_name, status) VALUES ('ip', 'list_documents', 'unknown')"
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, account_id, tool_name, status) "
                "VALUES ('account', 999999, 'list_documents', 'running')"
            )
        conn.rollback()


def test_oauth_clients_write_constraints_reject_unsupported_auth_method_and_empty_redirect_uris(
    migration_database_url: str,
) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, "
                "token_endpoint_auth_method, client_ip_hash) "
                "VALUES ('probe-1', 'probe', ARRAY['https://client.example/cb'], 'client_secret_basic', 'v1:probe')"
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, client_ip_hash) "
                "VALUES ('probe-2', 'probe', ARRAY[]::text[], 'v1:probe')"
            )
        conn.rollback()
        inserted = conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, client_ip_hash) "
            "VALUES ('probe-3', 'probe', ARRAY['https://client.example/cb'], 'v1:probe') "
            "RETURNING token_endpoint_auth_method"
        ).fetchone()
        assert inserted == ("none",)
        conn.rollback()


def test_oauth_consent_grants_codes_enforce_pkce_and_cascade_with_account(
    migration_database_url: str,
) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        account_id = int(
            conn.execute(
                "INSERT INTO accounts (email, password_hash) VALUES ('oauth-migration@example.com', 'x') RETURNING id"
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, client_ip_hash) "
            "VALUES ('migration-client', 'probe', ARRAY['https://client.example/cb'], 'v1:probe')"
        )
        grant_id = int(
            conn.execute(
                "INSERT INTO oauth_grants (account_id, client_id, resource, scope, expires_at) "
                "VALUES (%s, 'migration-client', 'https://mcp.example.test/mcp', 'mcp:read', "
                "now() + interval '30 days') RETURNING id",
                (account_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO oauth_consent_requests (request_id_hash, client_id, redirect_uri, resource, scope, "
            "code_challenge, account_id, expires_at) VALUES ('req-1', 'migration-client', "
            "'https://client.example/cb', 'https://mcp.example.test/mcp', 'mcp:read', 'challenge', %s, "
            "now() + interval '10 minutes')",
            (account_id,),
        )
        conn.commit()

        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute(
                "INSERT INTO oauth_consent_requests (request_id_hash, client_id, redirect_uri, resource, scope, "
                "code_challenge, expires_at) VALUES ('req-1', 'migration-client', 'https://client.example/cb', "
                "'https://mcp.example.test/mcp', 'mcp:read', 'challenge', now() + interval '10 minutes')"
            )
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(
                "INSERT INTO oauth_codes (code_hash, grant_id, client_id, account_id, redirect_uri, resource, "
                "scope, code_challenge, code_challenge_method, expires_at) VALUES ('code-plain', %s, "
                "'migration-client', %s, 'https://client.example/cb', 'https://mcp.example.test/mcp', 'mcp:read', "
                "'challenge', 'plain', now() + interval '5 minutes')",
                (grant_id, account_id),
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            conn.execute(
                "INSERT INTO oauth_grants (account_id, client_id, resource, scope, expires_at) "
                "VALUES (%s, 'missing-client', 'https://mcp.example.test/mcp', 'mcp:read', now() + interval '30 days')",
                (account_id,),
            )
        conn.execute(
            "INSERT INTO oauth_codes (code_hash, grant_id, client_id, account_id, redirect_uri, resource, scope, "
            "code_challenge, expires_at) VALUES ('code-1', %s, 'migration-client', %s, 'https://client.example/cb', "
            "'https://mcp.example.test/mcp', 'mcp:read', 'challenge', now() + interval '5 minutes')",
            (grant_id, account_id),
        )
        conn.commit()
        conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
        conn.commit()
        assert conn.execute("SELECT count(*) FROM oauth_grants").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM oauth_codes").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM oauth_consent_requests").fetchone()[0] == 0
        conn.execute("DELETE FROM oauth_clients WHERE client_id = 'migration-client'")
        conn.commit()


def test_oauth_tokens_require_unique_sha256_hashes_and_keep_history(
    migration_database_url: str,
) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        account_id = int(
            conn.execute(
                "INSERT INTO accounts (email, password_hash) VALUES ('oauth-tokens@example.com', 'x') RETURNING id"
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO oauth_clients (client_id, client_name, redirect_uris, client_ip_hash) "
            "VALUES ('token-client', 'probe', ARRAY['https://client.example/cb'], 'v1:probe')"
        )
        grant_id = int(
            conn.execute(
                "INSERT INTO oauth_grants (account_id, client_id, resource, scope, expires_at) "
                "VALUES (%s, 'token-client', 'https://mcp.example.test/mcp', 'mcp:read', "
                "now() + interval '30 days') RETURNING id",
                (account_id,),
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO oauth_tokens (grant_id, access_token_hash, refresh_token_hash, access_expires_at) "
            "VALUES (%s, 'a' || repeat('0', 63), 'r' || repeat('0', 63), now() + interval '1 hour')",
            (grant_id,),
        )
        conn.execute(
            "UPDATE oauth_tokens SET used_at = now(), revoked_at = now() WHERE grant_id = %s",
            (grant_id,),
        )
        conn.commit()
        assert conn.execute("SELECT count(*) FROM oauth_tokens WHERE used_at IS NOT NULL").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute(
                "INSERT INTO oauth_tokens (grant_id, access_token_hash, refresh_token_hash, access_expires_at) "
                "VALUES (%s, 'a' || repeat('0', 63), 'r-unique', now() + interval '1 hour')",
                (grant_id,),
            )
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute(
                "INSERT INTO oauth_tokens (grant_id, access_token_hash, refresh_token_hash, access_expires_at) "
                "VALUES (%s, 'a-unique', 'r' || repeat('0', 63), now() + interval '1 hour')",
                (grant_id,),
            )
        conn.execute("DELETE FROM oauth_grants WHERE id = %s", (grant_id,))
        conn.commit()
        assert conn.execute("SELECT count(*) FROM oauth_tokens").fetchone()[0] == 0
        conn.execute("DELETE FROM oauth_clients WHERE client_id = 'token-client'")
        conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
        conn.commit()


def _clear_budget_history(conn: Connection) -> None:
    conn.execute(
        "TRUNCATE budget_reservations, budget_days, mcp_calls, traces, turns RESTART IDENTITY CASCADE"
    )
    conn.commit()


def test_budget_mcp_owner_migration_round_trip_preserves_chat_and_blocks_losing_mcp_history(
    migration_database_url: str,
) -> None:
    config = alembic_config(migration_database_url)
    command.upgrade(config, "head")
    with psycopg.connect(migration_database_url) as conn:
        _clear_budget_history(conn)
    command.downgrade(config, "0007")

    # Dữ liệu chat cũ (trước 0008) phải đi qua upgrade → downgrade → upgrade nguyên vẹn.
    with psycopg.connect(migration_database_url) as conn:
        trace_id = int(
            conn.execute("INSERT INTO traces (question, status) VALUES ('cũ', 'answer') RETURNING id").fetchone()[0]
        )
        conn.execute("INSERT INTO budget_days (day) VALUES ('2026-12-06')")
        conn.execute(
            "INSERT INTO budget_reservations (trace_id, day, amount_usd) VALUES (%s, '2026-12-06', 0.005)",
            (trace_id,),
        )
        conn.commit()

    command.upgrade(config, "head")
    command.downgrade(config, "0007")
    with psycopg.connect(migration_database_url) as conn:
        legacy = conn.execute(
            "SELECT trace_id, day, amount_usd FROM budget_reservations WHERE trace_id = %s", (trace_id,)
        ).fetchone()
        assert legacy == (trace_id, date(2026, 12, 6), Decimal("0.005000"))
        columns = {
            row[0]
            for row in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'budget_reservations'::regclass AND attnum > 0"
            ).fetchall()
        }
        assert "mcp_call_id" not in columns
    command.upgrade(config, "head")

    # Có khoản giữ/lịch sử MCP thì downgrade phải chặn, không âm thầm xoá lịch sử chi tiêu.
    with psycopg.connect(migration_database_url) as conn:
        mcp_call_id = int(
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, tool_name, status) "
                "VALUES ('ip', 'search_traffic_law', 'ok') RETURNING id"
            ).fetchone()[0]
        )
        conn.execute(
            "INSERT INTO budget_reservations (mcp_call_id, day, amount_usd) "
            "VALUES (%s, '2026-12-06', 0.005)",
            (mcp_call_id,),
        )
        conn.commit()
    with pytest.raises(Exception, match="không xoá lịch sử"):
        command.downgrade(config, "0007")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0016"
        assert conn.execute(
            "SELECT count(*) FROM budget_reservations WHERE mcp_call_id = %s", (mcp_call_id,)
        ).fetchone()[0] == 1
        # Bỏ khoản giữ MCP nhưng vẫn còn bản ghi mcp_calls: downgrade 0007 cũng phải chặn.
        conn.execute("DELETE FROM budget_reservations WHERE mcp_call_id = %s", (mcp_call_id,))
        conn.commit()
    with pytest.raises(Exception, match="không xoá lịch sử"):
        command.downgrade(config, "0006")
    try:
        with psycopg.connect(migration_database_url) as conn:
            _clear_budget_history(conn)
    finally:
        command.upgrade(config, "head")


def test_budget_reservations_require_exactly_one_owner(migration_database_url: str) -> None:
    command.upgrade(alembic_config(migration_database_url), "head")
    with psycopg.connect(migration_database_url) as conn:
        _clear_budget_history(conn)
        trace_id = int(
            conn.execute("INSERT INTO traces (question, status) VALUES ('câu hỏi', 'error') RETURNING id").fetchone()[0]
        )
        mcp_call_id = int(
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, tool_name, status) "
                "VALUES ('ip', 'search_traffic_law', 'running') RETURNING id"
            ).fetchone()[0]
        )
        conn.execute("INSERT INTO budget_days (day) VALUES ('2026-12-06')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO budget_reservations (trace_id, mcp_call_id, day, amount_usd) "
                "VALUES (%s, %s, '2026-12-06', 0.005)",
                (trace_id, mcp_call_id),
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO budget_reservations (trace_id, mcp_call_id, day, amount_usd) "
                "VALUES (NULL, NULL, '2026-12-06', 0.005)"
            )
        conn.rollback()
        trace_id = int(
            conn.execute("INSERT INTO traces (question, status) VALUES ('câu hỏi', 'error') RETURNING id").fetchone()[0]
        )
        mcp_call_id = int(
            conn.execute(
                "INSERT INTO mcp_calls (principal_kind, tool_name, status) "
                "VALUES ('ip', 'search_traffic_law', 'running') RETURNING id"
            ).fetchone()[0]
        )
        conn.execute("INSERT INTO budget_days (day) VALUES ('2026-12-06') ON CONFLICT DO NOTHING")
        conn.execute(
            "INSERT INTO budget_reservations (mcp_call_id, day, amount_usd) "
            "VALUES (%s, '2026-12-06', 0.005)",
            (mcp_call_id,),
        )
        conn.commit()
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO budget_reservations (mcp_call_id, day, amount_usd) "
                "VALUES (%s, '2026-12-06', 0.005)",
                (mcp_call_id,),
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute("DELETE FROM mcp_calls WHERE id = %s", (mcp_call_id,))
        conn.rollback()
        _clear_budget_history(conn)


def test_copilot_migrations_round_trip_from_0012(migration_database_url: str) -> None:
    config = alembic_config(migration_database_url)
    copilot_tables = {
        "copilot_cases",
        "copilot_approved_excerpts",
        "copilot_runs",
        "copilot_run_steps",
        "copilot_run_events",
        "copilot_evidences",
        "copilot_approvals",
        "copilot_approval_evidences",
        "copilot_feedback_resolutions",
        "copilot_budget_months",
        "copilot_budget_reservations",
    }
    command.upgrade(config, "head")
    command.downgrade(config, "0012")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0012"
        assert not (copilot_tables & _tables(conn))

    command.upgrade(config, "0016")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0016"
        assert copilot_tables <= _tables(conn)
        indexes = dict(conn.execute("SELECT indexname, indexdef FROM pg_indexes").fetchall())
        assert "WHERE (status = 'running'::text)" in indexes["uq_copilot_runs_single_active"]
        triggers = [
            row[0]
            for row in conn.execute(
                "SELECT tgname FROM pg_trigger "
                "WHERE tgrelid = 'copilot_approvals'::regclass AND NOT tgisinternal"
            ).fetchall()
        ]
        assert triggers == ["trg_copilot_approvals_immutable"]

    command.downgrade(config, "0012")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0012"
        assert not (copilot_tables & _tables(conn))
        assert conn.execute("SELECT to_regprocedure('prevent_copilot_approval_mutation()')").fetchone()[0] is None

    command.upgrade(config, "0016")
    with psycopg.connect(migration_database_url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0016"
        assert copilot_tables <= _tables(conn)


def test_missing_test_database_url_is_a_hard_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    with pytest.raises(DatabaseNotConfigured):
        resolve_test_database()
