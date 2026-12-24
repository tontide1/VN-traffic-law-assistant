"""Lượt điều tra Copilot, bước thực thi và nhật ký sự kiện SSE (ADR-0015 §3, §4.2).

Revision ID: 0014
Revises: 0013
"""

from __future__ import annotations

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE copilot_runs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            case_id bigint NOT NULL REFERENCES copilot_cases (id) ON DELETE CASCADE,
            engine_mode text NOT NULL CHECK (engine_mode IN ('workflow', 'agent')),
            status text NOT NULL DEFAULT 'running' CHECK (
                status IN ('running', 'draft_ready', 'unverified', 'stopped',
                           'paused_restart', 'paused_budget', 'error')
            ),
            step_count integer NOT NULL DEFAULT 0 CHECK (step_count >= 0),
            tool_call_count integer NOT NULL DEFAULT 0 CHECK (tool_call_count >= 0),
            cost_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            cost_unknown boolean NOT NULL DEFAULT false,
            last_call_uncertain boolean NOT NULL DEFAULT false,
            state_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(state_json) = 'object'),
            draft_json jsonb,
            cancel_requested_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # Khóa cứng tối đa một vụ đang chạy ở tầng DB (AC02).
    op.execute(
        "CREATE UNIQUE INDEX uq_copilot_runs_single_active ON copilot_runs ((true)) WHERE status = 'running'"
    )
    op.execute("CREATE INDEX copilot_runs_case_idx ON copilot_runs (case_id, id DESC)")
    op.execute("CREATE INDEX copilot_runs_status_idx ON copilot_runs (status)")

    op.execute(
        """
        CREATE TABLE copilot_run_steps (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES copilot_runs (id) ON DELETE CASCADE,
            step_seq integer NOT NULL CHECK (step_seq >= 0),
            node_name text,
            tool_name text,
            status text NOT NULL CHECK (status IN ('started', 'completed', 'failed', 'skipped')),
            latency_ms integer CHECK (latency_ms IS NULL OR latency_ms >= 0),
            cost_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
            summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT copilot_run_steps_run_step_seq_key UNIQUE (run_id, step_seq)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE copilot_run_events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id bigint NOT NULL REFERENCES copilot_runs (id) ON DELETE CASCADE,
            event_seq integer NOT NULL CHECK (event_seq >= 0),
            event_type text NOT NULL CHECK (
                event_type IN ('step_started', 'tool_called', 'step_completed', 'budget_update',
                               'draft_ready', 'paused', 'error', 'done')
            ),
            payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT copilot_run_events_run_event_seq_key UNIQUE (run_id, event_seq)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS copilot_run_events")
    op.execute("DROP TABLE IF EXISTS copilot_run_steps")
    op.execute("DROP TABLE IF EXISTS copilot_runs")
