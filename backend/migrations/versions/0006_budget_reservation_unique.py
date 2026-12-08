"""Ràng buộc một khoản đặt giữ ngân sách cho mỗi trace.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE budget_reservations ADD CONSTRAINT budget_reservations_trace_id_key UNIQUE (trace_id)")
    op.execute("DROP INDEX budget_reservations_trace_idx")


def downgrade() -> None:
    op.execute("CREATE INDEX budget_reservations_trace_idx ON budget_reservations (trace_id)")
    op.execute("ALTER TABLE budget_reservations DROP CONSTRAINT budget_reservations_trace_id_key")
