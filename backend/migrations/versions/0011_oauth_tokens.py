"""Thế hệ access/refresh token OAuth 2.1 gắn grant, lưu hash SHA-256 và lịch sử đã dùng (ADR-0011).

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE oauth_tokens (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            grant_id bigint NOT NULL REFERENCES oauth_grants (id) ON DELETE CASCADE,
            access_token_hash text NOT NULL UNIQUE,
            refresh_token_hash text NOT NULL UNIQUE,
            access_expires_at timestamptz NOT NULL,
            used_at timestamptz,
            revoked_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX oauth_tokens_grant_idx ON oauth_tokens (grant_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS oauth_tokens")
