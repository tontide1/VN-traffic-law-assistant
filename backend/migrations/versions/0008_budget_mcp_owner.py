"""Khoản đặt giữ ngân sách dùng chung cho chat (`trace_id`) và MCP (`mcp_call_id`).

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE budget_reservations ALTER COLUMN trace_id DROP NOT NULL")
    op.execute("ALTER TABLE budget_reservations ADD COLUMN mcp_call_id bigint REFERENCES mcp_calls (id)")
    op.execute(
        "ALTER TABLE budget_reservations "
        "ADD CONSTRAINT budget_reservations_mcp_call_id_key UNIQUE (mcp_call_id)"
    )
    op.execute(
        "ALTER TABLE budget_reservations "
        "ADD CONSTRAINT budget_reservations_one_owner_check "
        "CHECK ((trace_id IS NOT NULL) <> (mcp_call_id IS NOT NULL))"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM budget_reservations WHERE mcp_call_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Không thể downgrade 0008: còn khoản đặt giữ MCP; không xoá lịch sử chi tiêu MCP';
            END IF;
        END $$;
        """
    )
    op.execute("ALTER TABLE budget_reservations DROP CONSTRAINT IF EXISTS budget_reservations_one_owner_check")
    op.execute("ALTER TABLE budget_reservations DROP CONSTRAINT IF EXISTS budget_reservations_mcp_call_id_key")
    op.execute("ALTER TABLE budget_reservations DROP COLUMN IF EXISTS mcp_call_id")
    op.execute("ALTER TABLE budget_reservations ALTER COLUMN trace_id SET NOT NULL")
