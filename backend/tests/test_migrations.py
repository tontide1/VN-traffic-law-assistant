"""Migration Alembic: chu trình upgrade → downgrade → upgrade và các bất biến DDL."""

from __future__ import annotations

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
    "corpus_meta",
    "doc_aliases",
    "documents",
    "feedback",
    "future_effectivity",
    "mcp_calls",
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
        assert version == "0007"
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


def test_missing_test_database_url_is_a_hard_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    with pytest.raises(DatabaseNotConfigured):
        resolve_test_database()
