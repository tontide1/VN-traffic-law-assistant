"""Nới khoá duy nhất của bảng tra cứu đã tính trước (ADR-0007).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-06

`corpus_v2` có 33 cạnh `via` active phân giải ra nhiều `resolved_chunk_id` (chunk `~n` của cùng
một provision) và một số chunk bãi bỏ mang nhiều dấu hiệu trên cùng `provision_id`, nên khoá cũ
`(chunk_id, source_id)` / `(chunk_id, provision_id, span)` chặn mất dữ liệu thật. Dùng
`UNIQUE NULLS NOT DISTINCT` để nhiều dòng `resolved_chunk_id = NULL` (cạnh `consolidated`) vẫn
giữ được tính duy nhất.
"""

from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE amendment_links DROP CONSTRAINT amendment_links_chunk_id_source_id_key")
    op.execute(
        """
        ALTER TABLE amendment_links
        ADD CONSTRAINT amendment_links_chunk_source_resolved_key
        UNIQUE NULLS NOT DISTINCT (chunk_id, source_id, resolved_chunk_id)
        """
    )
    op.execute("ALTER TABLE repeal_spans DROP CONSTRAINT repeal_spans_chunk_id_provision_id_span_key")
    op.execute(
        """
        ALTER TABLE repeal_spans
        ADD CONSTRAINT repeal_spans_chunk_prov_span_kind_key
        UNIQUE NULLS NOT DISTINCT (chunk_id, provision_id, span, kind)
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE repeal_spans DROP CONSTRAINT repeal_spans_chunk_prov_span_kind_key")
    op.execute(
        """
        ALTER TABLE repeal_spans
        ADD CONSTRAINT repeal_spans_chunk_id_provision_id_span_key UNIQUE (chunk_id, provision_id, span)
        """
    )
    op.execute("ALTER TABLE amendment_links DROP CONSTRAINT amendment_links_chunk_source_resolved_key")
    op.execute(
        """
        ALTER TABLE amendment_links
        ADD CONSTRAINT amendment_links_chunk_id_source_id_key UNIQUE (chunk_id, source_id)
        """
    )
