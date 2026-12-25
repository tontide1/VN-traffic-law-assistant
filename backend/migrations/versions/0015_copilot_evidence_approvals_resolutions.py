"""Bằng chứng, phiếu duyệt append-only và đóng phản hồi (ADR-0015 §2, §4.2).

Revision ID: 0015
Revises: 0014
"""

from __future__ import annotations

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE copilot_evidences (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            case_id bigint NOT NULL REFERENCES copilot_cases (id) ON DELETE CASCADE,
            run_id bigint REFERENCES copilot_runs (id) ON DELETE SET NULL,
            source_origin text NOT NULL CHECK (source_origin IN ('fetcher', 'admin_manual')),
            evidence_kind text NOT NULL CHECK (
                evidence_kind IN ('full_text', 'metadata_property', 'effectivity_history',
                                  'amending_act', 'repealing_act', 'consolidated_act',
                                  'official_gazette', 'corpus_snapshot', 'blocked_or_unreadable')
            ),
            facts_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(facts_json) = 'array'),
            url text,
            final_url text,
            accessed_at timestamptz NOT NULL DEFAULT now(),
            http_status integer,
            content_type text,
            sha256 text CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'),
            byte_length bigint CHECK (byte_length IS NULL OR byte_length >= 0),
            storage_relpath text,
            excerpt_text text,
            pinned_for_approval boolean NOT NULL DEFAULT false,
            facts_confirmed_by_account_id bigint REFERENCES accounts (id) ON DELETE SET NULL,
            facts_confirmed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX copilot_evidences_case_idx ON copilot_evidences (case_id)")
    op.execute("CREATE INDEX copilot_evidences_run_idx ON copilot_evidences (run_id)")
    op.execute("CREATE INDEX copilot_evidences_sha256_idx ON copilot_evidences (sha256) WHERE sha256 IS NOT NULL")

    op.execute(
        """
        CREATE TABLE copilot_approvals (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            case_id bigint NOT NULL REFERENCES copilot_cases (id) ON DELETE RESTRICT,
            run_id bigint REFERENCES copilot_runs (id) ON DELETE RESTRICT,
            approval_mode text NOT NULL CHECK (approval_mode IN ('manual', 'ai_assisted')),
            supersedes_approval_id bigint REFERENCES copilot_approvals (id) ON DELETE RESTRICT,
            approved_by_account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE RESTRICT,
            agent_draft_snapshot jsonb,
            final_decision_json jsonb NOT NULL CHECK (jsonb_typeof(final_decision_json) = 'object'),
            decision text NOT NULL CHECK (btrim(decision) <> ''),
            approved_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT copilot_approvals_mode_check CHECK (
                (approval_mode = 'manual' AND run_id IS NULL)
                OR (approval_mode = 'ai_assisted' AND run_id IS NOT NULL
                    AND agent_draft_snapshot IS NOT NULL)
            )
        )
        """
    )
    op.execute("CREATE INDEX copilot_approvals_case_idx ON copilot_approvals (case_id, id DESC)")
    op.execute("CREATE INDEX copilot_approvals_supersedes_idx ON copilot_approvals (supersedes_approval_id)")

    # Cưỡng chế append-only ở tầng PostgreSQL; không gắn BEFORE TRUNCATE để fixture dọn bảng test chạy được.
    op.execute(
        """
        CREATE FUNCTION prevent_copilot_approval_mutation() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'copilot_approvals là bảng append-only: không cho phép %', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_copilot_approvals_immutable
        BEFORE UPDATE OR DELETE ON copilot_approvals
        FOR EACH ROW EXECUTE FUNCTION prevent_copilot_approval_mutation()
        """
    )

    op.execute(
        """
        CREATE TABLE copilot_approval_evidences (
            approval_id bigint NOT NULL REFERENCES copilot_approvals (id) ON DELETE RESTRICT,
            evidence_id bigint NOT NULL REFERENCES copilot_evidences (id) ON DELETE RESTRICT,
            PRIMARY KEY (approval_id, evidence_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX copilot_approval_evidences_evidence_idx ON copilot_approval_evidences (evidence_id)"
    )

    op.execute(
        """
        CREATE TABLE copilot_feedback_resolutions (
            feedback_kind text NOT NULL CHECK (feedback_kind IN ('rating', 'citation')),
            feedback_id bigint NOT NULL,
            resolved_by_account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE RESTRICT,
            resolved_at timestamptz NOT NULL DEFAULT now(),
            resolution_note text,
            linked_case_id bigint REFERENCES copilot_cases (id) ON DELETE SET NULL,
            PRIMARY KEY (feedback_kind, feedback_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX copilot_feedback_resolutions_case_idx ON copilot_feedback_resolutions (linked_case_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS copilot_feedback_resolutions")
    op.execute("DROP TABLE IF EXISTS copilot_approval_evidences")
    op.execute("DROP TABLE IF EXISTS copilot_approvals")
    op.execute("DROP FUNCTION IF EXISTS prevent_copilot_approval_mutation()")
    op.execute("DROP TABLE IF EXISTS copilot_evidences")
