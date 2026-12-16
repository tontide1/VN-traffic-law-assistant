"""Bảng nhật ký Lượt gọi công cụ MCP tách khỏi traces (ADR-0011).

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE mcp_calls (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            principal_kind text NOT NULL CHECK (principal_kind IN ('account', 'ip', 'static_token')),
            account_id bigint REFERENCES accounts (id) ON DELETE SET NULL,
            client_ip_hash text,
            tool_name text NOT NULL,
            rerank_used boolean NOT NULL DEFAULT false,
            degraded boolean NOT NULL DEFAULT false,
            cost_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            latency_ms integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
            status text NOT NULL CHECK (status IN ('running', 'ok', 'error', 'cancelled')),
            error_code text,
            CHECK (principal_kind = 'account' OR account_id IS NULL)
        )
        """
    )
    op.execute("CREATE INDEX mcp_calls_account_created_idx ON mcp_calls (account_id, created_at)")
    op.execute("CREATE INDEX mcp_calls_ip_created_idx ON mcp_calls (client_ip_hash, created_at)")


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM mcp_calls) THEN
                RAISE EXCEPTION 'Không thể downgrade 0007: bảng mcp_calls còn lịch sử; không xoá lịch sử Lượt gọi MCP';
            END IF;
        END $$;
        """
    )
    op.execute("DROP TABLE IF EXISTS mcp_calls")
