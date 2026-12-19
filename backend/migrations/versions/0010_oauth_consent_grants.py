"""Bảng consent, grant và authorization code OAuth 2.1 cho Remote MCP Server (ADR-0011).

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE oauth_grants (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            client_id text NOT NULL REFERENCES oauth_clients (client_id),
            resource text NOT NULL,
            scope text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            last_used_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX oauth_grants_account_idx ON oauth_grants (account_id, revoked_at, expires_at)")
    op.execute("CREATE INDEX oauth_grants_client_idx ON oauth_grants (client_id)")

    op.execute(
        """
        CREATE TABLE oauth_consent_requests (
            request_id_hash text PRIMARY KEY,
            client_id text NOT NULL REFERENCES oauth_clients (client_id),
            redirect_uri text NOT NULL,
            resource text NOT NULL,
            scope text NOT NULL,
            code_challenge text NOT NULL,
            state text,
            csrf_nonce_hash text,
            account_id bigint REFERENCES accounts (id) ON DELETE CASCADE,
            session_id bigint REFERENCES sessions (id) ON DELETE CASCADE,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz
        )
        """
    )
    op.execute(
        "CREATE INDEX oauth_consent_requests_account_idx ON oauth_consent_requests (account_id) "
        "WHERE account_id IS NOT NULL"
    )
    op.execute("CREATE INDEX oauth_consent_requests_expires_idx ON oauth_consent_requests (expires_at)")

    op.execute(
        """
        CREATE TABLE oauth_codes (
            code_hash text PRIMARY KEY,
            grant_id bigint NOT NULL REFERENCES oauth_grants (id) ON DELETE CASCADE,
            client_id text NOT NULL REFERENCES oauth_clients (client_id),
            account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
            redirect_uri text NOT NULL,
            resource text NOT NULL,
            scope text NOT NULL,
            code_challenge text NOT NULL,
            code_challenge_method text NOT NULL DEFAULT 'S256'
                CHECK (code_challenge_method = 'S256'),
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX oauth_codes_grant_idx ON oauth_codes (grant_id)")
    op.execute("CREATE INDEX oauth_codes_account_idx ON oauth_codes (account_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS oauth_codes")
    op.execute("DROP TABLE IF EXISTS oauth_consent_requests")
    op.execute("DROP TABLE IF EXISTS oauth_grants")
