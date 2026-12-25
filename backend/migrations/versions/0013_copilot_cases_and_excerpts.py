"""Hồ sơ Copilot và trích đoạn đã che PII được duyệt (ADR-0015 §2, §4.2).

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE copilot_cases (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_kind text NOT NULL CHECK (source_kind IN ('schedule', 'feedback')),
            schedule_key text,
            feedback_kind text CHECK (feedback_kind IN ('rating', 'citation')),
            feedback_id bigint,
            target_doc_id text,
            target_scope_level text NOT NULL DEFAULT 'document'
                CHECK (target_scope_level IN ('document', 'article', 'clause', 'point', 'annex')),
            target_provision_ref text,
            check_as_of_date date NOT NULL DEFAULT ((now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date),
            status text NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'unverified', 'ready_for_review', 'approved', 'closed')),
            due_at timestamptz,
            closed_at timestamptz,
            closed_by_account_id bigint REFERENCES accounts (id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT copilot_cases_schedule_key_key UNIQUE (schedule_key),
            CONSTRAINT copilot_cases_feedback_ref_key UNIQUE (feedback_kind, feedback_id),
            CONSTRAINT copilot_cases_source_ref_check CHECK (
                (source_kind = 'schedule' AND schedule_key IS NOT NULL
                    AND btrim(schedule_key) <> ''
                    AND feedback_kind IS NULL AND feedback_id IS NULL)
                OR (source_kind = 'feedback' AND schedule_key IS NULL
                    AND feedback_kind IS NOT NULL AND feedback_id IS NOT NULL)
            ),
            CONSTRAINT copilot_cases_scope_ref_check CHECK (
                target_scope_level = 'document'
                OR (target_provision_ref IS NOT NULL AND btrim(target_provision_ref) <> '')
            ),
            CONSTRAINT copilot_cases_closed_check CHECK ((status = 'closed') = (closed_at IS NOT NULL))
        )
        """
    )
    op.execute("CREATE INDEX copilot_cases_source_status_idx ON copilot_cases (source_kind, status)")
    op.execute("CREATE INDEX copilot_cases_due_idx ON copilot_cases (due_at)")
    op.execute("CREATE INDEX copilot_cases_closed_idx ON copilot_cases (closed_at) WHERE closed_at IS NOT NULL")

    op.execute(
        """
        CREATE TABLE copilot_approved_excerpts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            case_id bigint NOT NULL REFERENCES copilot_cases (id) ON DELETE CASCADE,
            source_field text NOT NULL CHECK (btrim(source_field) <> ''),
            redacted_text text NOT NULL CHECK (btrim(redacted_text) <> ''),
            approved_by_account_id bigint NOT NULL REFERENCES accounts (id) ON DELETE RESTRICT,
            approved_at timestamptz NOT NULL DEFAULT now(),
            revoked_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX copilot_approved_excerpts_case_idx ON copilot_approved_excerpts (case_id)")
    op.execute(
        "CREATE INDEX copilot_approved_excerpts_active_idx ON copilot_approved_excerpts (case_id) "
        "WHERE revoked_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS copilot_approved_excerpts")
    op.execute("DROP TABLE IF EXISTS copilot_cases")
