"""Extension bỏ dấu, bảng nghiệp vụ, auth, trace, ngân sách và chỉ mục tìm kiếm không dấu.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05

Theo ADR-0008/ADR-0009: `traces` là bản ghi kiểm toán mọi lượt, `turns` chỉ cho user đăng nhập;
đặt giữ ngân sách theo ngày bằng một dòng `budget_days`.
"""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Ghim schema `public` và gọi `public.unaccent`: index biểu thức được parse với
    # search_path rút gọn (pg_catalog, pg_temp) nên tên không định danh schema sẽ không resolve.
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    op.execute(
        """
        CREATE FUNCTION fold_vietnamese(text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        AS $$ SELECT replace(public.unaccent(lower($1)), 'đ', 'd') $$
        """
    )

    op.execute(
        """
        CREATE TABLE accounts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            email text NOT NULL,
            password_hash text NOT NULL,
            display_name text,
            is_admin boolean NOT NULL DEFAULT false,
            role text NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin', 'super_admin')),
            locked boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX accounts_email_lower_key ON accounts (lower(email))")

    op.execute(
        """
        CREATE TABLE sessions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            token_hash text NOT NULL UNIQUE,
            scope text NOT NULL CHECK (scope IN ('user', 'admin')),
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX sessions_account_idx ON sessions (account_id)")
    op.execute("CREATE INDEX sessions_expires_idx ON sessions (expires_at)")

    op.execute(
        """
        CREATE TABLE conversations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            title text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX conversations_account_idx ON conversations (account_id, updated_at DESC)")

    op.execute(
        """
        CREATE TABLE traces (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id bigint REFERENCES accounts (id) ON DELETE SET NULL,
            conversation_id bigint REFERENCES conversations (id) ON DELETE SET NULL,
            client_ip_hash text,
            question text,
            status text NOT NULL CHECK (
                status IN ('answer', 'answer_warning', 'refusal', 'xa_giao', 'error', 'budget')
            ),
            intent text,
            degraded boolean NOT NULL DEFAULT false,
            cost_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            latency_ms integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
            detail jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX traces_created_idx ON traces (created_at DESC)")
    op.execute("CREATE INDEX traces_account_created_idx ON traces (account_id, created_at DESC)")
    op.execute("CREATE INDEX traces_conversation_idx ON traces (conversation_id)")
    op.execute("CREATE INDEX traces_status_idx ON traces (status)")
    op.execute("CREATE INDEX traces_ip_created_idx ON traces (client_ip_hash, created_at DESC)")

    op.execute(
        """
        CREATE TABLE turns (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            conversation_id bigint NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
            trace_id bigint NOT NULL UNIQUE REFERENCES traces (id) ON DELETE CASCADE,
            question text NOT NULL,
            payload jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX turns_conversation_created_idx ON turns (conversation_id, created_at)")

    op.execute(
        """
        CREATE TABLE feedback (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            trace_id bigint NOT NULL UNIQUE REFERENCES traces (id) ON DELETE CASCADE,
            account_id bigint REFERENCES accounts (id) ON DELETE SET NULL,
            rating smallint NOT NULL CHECK (rating IN (-1, 1)),
            note text,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX feedback_account_idx ON feedback (account_id)")

    op.execute(
        """
        CREATE TABLE citation_reports (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            trace_id bigint NOT NULL REFERENCES traces (id) ON DELETE CASCADE,
            chunk_id text NOT NULL,
            reason text NOT NULL CHECK (
                reason IN ('sai_so_hieu', 'sai_dieu_khoan', 'noi_dung_lech', 'het_hieu_luc')
            ),
            note text,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (trace_id, chunk_id, reason)
        )
        """
    )
    op.execute("CREATE INDEX citation_reports_trace_idx ON citation_reports (trace_id)")

    op.execute(
        """
        CREATE TABLE settings (
            key text PRIMARY KEY,
            ciphertext bytea NOT NULL,
            nonce bytea NOT NULL,
            version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
            updated_at timestamptz NOT NULL DEFAULT now(),
            updated_by text
        )
        """
    )

    op.execute(
        """
        CREATE TABLE budget_days (
            day date PRIMARY KEY,
            spent_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
            reserved_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE budget_reservations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            trace_id bigint NOT NULL REFERENCES traces (id) ON DELETE CASCADE,
            day date NOT NULL REFERENCES budget_days (day) ON DELETE CASCADE,
            amount_usd numeric(12, 6) NOT NULL CHECK (amount_usd > 0),
            created_at timestamptz NOT NULL DEFAULT now(),
            settled_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX budget_reservations_trace_idx ON budget_reservations (trace_id)")
    op.execute(
        "CREATE INDEX budget_reservations_open_idx ON budget_reservations (created_at) WHERE settled_at IS NULL"
    )

    # Chỉ mục GIN cho tìm kiếm không dấu; tạo sau hàm vì index biểu thức cần hàm IMMUTABLE.
    op.execute("CREATE INDEX chunks_text_trgm_idx ON chunks USING gin (fold_vietnamese(text) gin_trgm_ops)")
    op.execute("CREATE INDEX doc_aliases_alias_trgm_idx ON doc_aliases USING gin (alias gin_trgm_ops)")
    op.execute("CREATE INDEX conversations_title_trgm_idx ON conversations USING gin (fold_vietnamese(title) gin_trgm_ops)")
    op.execute("CREATE INDEX traces_question_trgm_idx ON traces USING gin (fold_vietnamese(question) gin_trgm_ops)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS chunks_text_trgm_idx")
    op.execute("DROP INDEX IF EXISTS doc_aliases_alias_trgm_idx")
    op.execute("DROP TABLE IF EXISTS budget_reservations")
    op.execute("DROP TABLE IF EXISTS budget_days")
    op.execute("DROP TABLE IF EXISTS settings")
    op.execute("DROP TABLE IF EXISTS citation_reports")
    op.execute("DROP TABLE IF EXISTS feedback")
    op.execute("DROP TABLE IF EXISTS turns")
    op.execute("DROP TABLE IF EXISTS traces")
    op.execute("DROP TABLE IF EXISTS conversations")
    op.execute("DROP TABLE IF EXISTS sessions")
    op.execute("DROP TABLE IF EXISTS accounts")
    op.execute("DROP FUNCTION IF EXISTS fold_vietnamese(text)")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
    op.execute("DROP EXTENSION IF EXISTS unaccent")
