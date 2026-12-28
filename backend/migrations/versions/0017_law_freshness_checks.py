"""Bảng lịch và kết quả kiểm tra văn bản luật định kỳ 30 ngày (ADR-0018).

Revision ID: 0017_law_freshness_checks
Revises: 0016_copilot_monthly_budget
Create Date: 2026-12-28 23:00:00+07:00
"""

from __future__ import annotations

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE law_check_schedule (
            id SMALLINT PRIMARY KEY CHECK (id = 1),
            enabled BOOLEAN NOT NULL DEFAULT true,
            interval_days INTEGER NOT NULL DEFAULT 30 CHECK (interval_days BETWEEN 1 AND 365),
            last_run_at TIMESTAMPTZ,
            next_run_at TIMESTAMPTZ,
            last_status TEXT NOT NULL DEFAULT 'idle'
                CHECK (last_status IN ('idle', 'running', 'completed', 'paused_budget', 'stopped', 'error')),
            last_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        INSERT INTO law_check_schedule (id, enabled, interval_days, next_run_at)
        VALUES (1, true, 30, now() + INTERVAL '30 days')
        ON CONFLICT (id) DO NOTHING;

        CREATE TABLE law_check_results (
            id BIGSERIAL PRIMARY KEY,
            doc_id TEXT NOT NULL,
            provision_ref TEXT,
            trigger_kind TEXT NOT NULL CHECK (trigger_kind IN ('manual', 'scheduled')),
            status TEXT NOT NULL CHECK (
                status IN ('running', 'up_to_date', 'outdated', 'repealed', 'unverified', 'error')
            ),
            summary TEXT NOT NULL DEFAULT '',
            amending_docs JSONB NOT NULL DEFAULT '[]'::jsonb,
            sources JSONB NOT NULL DEFAULT '[]'::jsonb,
            cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
            checked_by_account_id BIGINT REFERENCES accounts(id) ON DELETE SET NULL,
            checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ,
            acknowledged_at TIMESTAMPTZ,
            acknowledged_by_account_id BIGINT REFERENCES accounts(id) ON DELETE SET NULL
        );

        CREATE INDEX idx_law_check_results_doc_checked
            ON law_check_results (doc_id, checked_at DESC);
        CREATE INDEX idx_law_check_results_status_checked
            ON law_check_results (status, checked_at DESC);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_law_check_results_status_checked;
        DROP INDEX IF EXISTS idx_law_check_results_doc_checked;
        DROP TABLE IF EXISTS law_check_results;
        DROP TABLE IF EXISTS law_check_schedule;
        """
    )
