"""Ngân sách tháng Copilot độc lập với sổ ngày của Chat (ADR-0015 §3, §4.2).

Revision ID: 0016
Revises: 0015
"""

from __future__ import annotations

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE copilot_budget_months (
            month text PRIMARY KEY CHECK (month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
            spent_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
            reserved_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE copilot_budget_reservations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            month text NOT NULL REFERENCES copilot_budget_months (month) ON DELETE CASCADE,
            owner_kind text NOT NULL CHECK (owner_kind IN ('run_call', 'companion_call', 'eval_call')),
            run_id bigint REFERENCES copilot_runs (id) ON DELETE SET NULL,
            step_seq integer CHECK (step_seq IS NULL OR step_seq >= 0),
            attempt integer NOT NULL DEFAULT 1 CHECK (attempt >= 1),
            companion_turn_id text,
            eval_call_key text,
            call_state text NOT NULL DEFAULT 'reserved' CHECK (
                call_state IN ('reserved', 'dispatched', 'completed', 'uncertain_crash')
            ),
            amount_usd numeric(12, 6) NOT NULL CHECK (amount_usd > 0),
            actual_usd numeric(12, 6) CHECK (actual_usd IS NULL OR actual_usd >= 0),
            settled_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT copilot_budget_reservations_owner_check CHECK (
                (owner_kind = 'run_call' AND run_id IS NOT NULL
                    AND companion_turn_id IS NULL AND eval_call_key IS NULL)
                OR (owner_kind = 'companion_call' AND run_id IS NULL
                    AND companion_turn_id IS NOT NULL AND btrim(companion_turn_id) <> ''
                    AND eval_call_key IS NULL)
                OR (owner_kind = 'eval_call' AND run_id IS NULL AND companion_turn_id IS NULL
                    AND eval_call_key IS NOT NULL AND btrim(eval_call_key) <> '')
            ),
            CONSTRAINT copilot_budget_reservations_settlement_check
                CHECK ((actual_usd IS NULL) = (settled_at IS NULL))
        )
        """
    )
    op.execute("CREATE INDEX copilot_budget_reservations_month_idx ON copilot_budget_reservations (month)")
    op.execute("CREATE INDEX copilot_budget_reservations_run_idx ON copilot_budget_reservations (run_id)")
    op.execute(
        "CREATE INDEX copilot_budget_reservations_open_idx ON copilot_budget_reservations (month, created_at) "
        "WHERE settled_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS copilot_budget_reservations")
    op.execute("DROP TABLE IF EXISTS copilot_budget_months")
