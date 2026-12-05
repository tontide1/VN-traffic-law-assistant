"""Bảng tra cứu pháp lý tính trước: alias, sửa đổi 3 cấp, bãi bỏ, hiệu lực tương lai.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05

Theo ADR-0007: phân biệt sửa đổi đã hợp nhất (consolidated) và hậu văn bản (active),
ánh xạ đích theo 3 cấp exact → parent → children.
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE doc_aliases (
            alias text NOT NULL,
            doc_id text NOT NULL REFERENCES documents (doc_id) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('number', 'part_of', 'consolidates', 'title', 'short', 'label')),
            note text NOT NULL DEFAULT '',
            PRIMARY KEY (alias, doc_id)
        )
        """
    )
    op.execute("CREATE INDEX doc_aliases_doc_idx ON doc_aliases (doc_id)")
    op.execute("CREATE INDEX doc_aliases_alias_idx ON doc_aliases (alias)")

    op.execute(
        """
        CREATE TABLE amendment_links (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            chunk_id text NOT NULL REFERENCES chunks (chunk_id) ON DELETE CASCADE,
            source_doc text NOT NULL,
            source_id text NOT NULL,
            target_doc text NOT NULL DEFAULT '',
            target_id text,
            link_kind text NOT NULL CHECK (link_kind IN ('consolidated', 'active')),
            resolution text NOT NULL CHECK (resolution IN ('exact', 'parent', 'children', 'none')),
            resolved_chunk_id text REFERENCES chunks (chunk_id) ON DELETE SET NULL,
            note text NOT NULL DEFAULT '',
            UNIQUE (chunk_id, source_id)
        )
        """
    )
    op.execute("CREATE INDEX amendment_links_resolved_idx ON amendment_links (resolved_chunk_id)")
    op.execute("CREATE INDEX amendment_links_kind_idx ON amendment_links (link_kind)")

    op.execute(
        """
        CREATE TABLE repeal_spans (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            chunk_id text NOT NULL REFERENCES chunks (chunk_id) ON DELETE CASCADE,
            provision_id text,
            span text NOT NULL DEFAULT '',
            start integer,
            "end" integer,
            kind text NOT NULL CHECK (kind IN ('provision', 'phrase', 'stub')),
            historical_only boolean NOT NULL DEFAULT true,
            UNIQUE (chunk_id, provision_id, span)
        )
        """
    )
    op.execute("CREATE INDEX repeal_spans_chunk_idx ON repeal_spans (chunk_id)")

    op.execute(
        """
        CREATE TABLE future_effectivity (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            chunk_id text NOT NULL REFERENCES chunks (chunk_id) ON DELETE CASCADE,
            provision_id text NOT NULL,
            source_doc text NOT NULL,
            effective_from date NOT NULL,
            source_quote text NOT NULL DEFAULT '',
            applies_to text NOT NULL CHECK (applies_to IN ('effectivity', 'content')),
            note text NOT NULL DEFAULT '',
            UNIQUE (chunk_id, provision_id, effective_from)
        )
        """
    )
    op.execute("CREATE INDEX future_effectivity_from_idx ON future_effectivity (effective_from)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS future_effectivity")
    op.execute("DROP TABLE IF EXISTS repeal_spans")
    op.execute("DROP TABLE IF EXISTS amendment_links")
    op.execute("DROP TABLE IF EXISTS doc_aliases")
