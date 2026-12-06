"""Bổ sung cột tìm kiếm lượt hỏi và quyết toán ngân sách thực tế (P4 / ADR-0008).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-06

`turns.answer_text` + GIN trigram cho tìm kiếm không dấu; `budget_reservations.actual_usd`
để `settle` idempotent và vẫn cộng được chi phí thật nếu reservation đã bị dọn mồ côi trước
khi finalizer kịp chạy.
"""

from __future__ import annotations

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE turns ADD COLUMN answer_text text")
    op.execute("CREATE INDEX turns_question_trgm_idx ON turns USING gin (fold_vietnamese(question) gin_trgm_ops)")
    op.execute("CREATE INDEX turns_answer_trgm_idx ON turns USING gin (fold_vietnamese(answer_text) gin_trgm_ops)")
    op.execute("ALTER TABLE budget_reservations ADD COLUMN actual_usd numeric(12, 6) CHECK (actual_usd >= 0)")


def downgrade() -> None:
    op.execute("ALTER TABLE budget_reservations DROP COLUMN IF EXISTS actual_usd")
    op.execute("DROP INDEX IF EXISTS turns_answer_trgm_idx")
    op.execute("DROP INDEX IF EXISTS turns_question_trgm_idx")
    op.execute("ALTER TABLE turns DROP COLUMN IF EXISTS answer_text")
