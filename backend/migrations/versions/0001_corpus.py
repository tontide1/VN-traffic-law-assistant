"""Bảng corpus: corpus_meta, documents, provisions, chunks, relations.

Revision ID: 0001
Revises:
Create Date: 2026-12-05

Khớp `corpus_v2/SCHEMA.md`. Bảng giữ khoá tự nhiên dạng text vì corpus là dữ liệu đóng băng.
"""

from __future__ import annotations

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        """
        CREATE TABLE corpus_meta (
            id boolean PRIMARY KEY DEFAULT true CHECK (id),
            dataset_version text NOT NULL,
            manifest_sha256 text NOT NULL,
            built_at date,
            loaded_at timestamptz NOT NULL DEFAULT now(),
            counts jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )

    op.execute(
        """
        CREATE TABLE documents (
            doc_id text PRIMARY KEY,
            number text NOT NULL,
            type text NOT NULL CHECK (type IN ('luat', 'nghi-dinh', 'thong-tu', 'vbhn')),
            kind text NOT NULL,
            label text NOT NULL,
            title text,
            issued date,
            effective date,
            status text NOT NULL CHECK (status IN ('in-force', 'in-force-amended', 'repealed', 'superseded')),
            status_note text NOT NULL DEFAULT '',
            "index" boolean NOT NULL DEFAULT false,
            loaded boolean NOT NULL DEFAULT false,
            source text,
            sources text[] NOT NULL DEFAULT '{}',
            parser text,
            units text[] NOT NULL DEFAULT '{}',
            part_of text REFERENCES documents (doc_id) ON DELETE SET NULL,
            part_of_loaded boolean NOT NULL DEFAULT false,
            consolidates text[] NOT NULL DEFAULT '{}',
            "filter" jsonb,
            articles_total integer NOT NULL DEFAULT 0,
            articles_kept integer NOT NULL DEFAULT 0,
            nodes_total integer NOT NULL DEFAULT 0,
            nodes_kept integer NOT NULL DEFAULT 0
        )
        """
    )
    op.execute('CREATE INDEX documents_status_idx ON documents (status)')
    op.execute('CREATE INDEX documents_index_idx ON documents ("index") WHERE "index"')
    op.execute("CREATE INDEX documents_part_of_idx ON documents (part_of)")

    op.execute(
        """
        CREATE TABLE provisions (
            doc_id text NOT NULL REFERENCES documents (doc_id) ON DELETE CASCADE,
            "order" integer NOT NULL,
            id text,
            kind text NOT NULL,
            address text,
            parent text,
            title text,
            text text NOT NULL,
            chapter text,
            chapter_title text,
            section text,
            section_title text,
            annex_note text,
            "index" boolean NOT NULL DEFAULT true,
            status text NOT NULL CHECK (status IN ('con_hieu_luc', 'bi_sua_doi', 'bi_bai_bo')),
            status_via text[] NOT NULL DEFAULT '{}',
            status_inherited_from text,
            PRIMARY KEY (doc_id, "order")
        )
        """
    )
    op.execute('CREATE UNIQUE INDEX provisions_id_key ON provisions (id) WHERE id IS NOT NULL')
    op.execute("CREATE INDEX provisions_parent_idx ON provisions (parent)")
    op.execute("CREATE INDEX provisions_status_idx ON provisions (status)")
    op.execute('CREATE INDEX provisions_doc_order_idx ON provisions (doc_id, "order")')

    op.execute(
        """
        CREATE TABLE chunks (
            chunk_id text PRIMARY KEY,
            provision_id text NOT NULL,
            doc_id text NOT NULL REFERENCES documents (doc_id) ON DELETE CASCADE,
            kind text NOT NULL,
            part text CHECK (part IN ('tail', 'split')),
            clause_id text,
            chapter text,
            chapter_title text,
            section text,
            section_title text,
            header text NOT NULL,
            body text NOT NULL,
            text text NOT NULL,
            footnotes jsonb NOT NULL DEFAULT '[]'::jsonb,
            n_tokens integer NOT NULL CHECK (n_tokens >= 0),
            status text NOT NULL CHECK (status IN ('con_hieu_luc', 'bi_sua_doi')),
            via text[] NOT NULL DEFAULT '{}',
            repealed_payload text[] NOT NULL DEFAULT '{}',
            embedding vector(1024) NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX chunks_doc_idx ON chunks (doc_id)")
    op.execute("CREATE INDEX chunks_provision_idx ON chunks (provision_id)")
    op.execute("CREATE INDEX chunks_clause_idx ON chunks (clause_id)")
    op.execute("CREATE INDEX chunks_via_idx ON chunks USING gin (via)")
    op.execute("CREATE INDEX chunks_repealed_payload_idx ON chunks USING gin (repealed_payload)")

    op.execute(
        """
        CREATE TABLE relations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            level text NOT NULL CHECK (level IN ('provision', 'document')),
            kind text NOT NULL CHECK (
                kind IN ('tham_chieu', 'thay_the', 'sua_doi', 'bo_sung', 'bai_bo',
                         'consolidate', 'amend', 'repeal', 'guide')
            ),
            source_doc text NOT NULL,
            target_doc text NOT NULL DEFAULT '',
            source_id text,
            target_id text,
            span text,
            start integer,
            "end" integer,
            detail text,
            origin text,
            resolution text,
            note text NOT NULL DEFAULT ''
        )
        """
    )
    op.execute("CREATE INDEX relations_source_doc_idx ON relations (source_doc)")
    op.execute("CREATE INDEX relations_target_doc_idx ON relations (target_doc)")
    op.execute("CREATE INDEX relations_source_id_idx ON relations (source_id)")
    op.execute("CREATE INDEX relations_target_id_idx ON relations (target_id)")
    op.execute("CREATE INDEX relations_level_kind_idx ON relations (level, kind)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS relations")
    op.execute("DROP TABLE IF EXISTS chunks")
    op.execute("DROP TABLE IF EXISTS provisions")
    op.execute("DROP TABLE IF EXISTS documents")
    op.execute("DROP TABLE IF EXISTS corpus_meta")
    op.execute("DROP EXTENSION IF EXISTS vector")
