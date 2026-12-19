"""Bảng client OAuth đăng ký động (DCR) cho Remote MCP Server (ADR-0011).

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE oauth_clients (
            client_id text PRIMARY KEY,
            client_name text NOT NULL,
            redirect_uris text[] NOT NULL CHECK (cardinality(redirect_uris) > 0),
            token_endpoint_auth_method text NOT NULL DEFAULT 'none'
                CHECK (token_endpoint_auth_method = 'none'),
            created_at timestamptz NOT NULL DEFAULT now(),
            client_ip_hash text NOT NULL,
            last_used_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX oauth_clients_ip_created_idx ON oauth_clients (client_ip_hash, created_at)")
    op.execute(
        "CREATE INDEX oauth_clients_unused_idx ON oauth_clients (created_at) WHERE last_used_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS oauth_clients")
