"""LLM decision audit log for signal replay runs.

Revision ID: 0033_signal_replay_decisions
Revises: 0032_state_corrections
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0033_signal_replay_decisions"
down_revision: Union[str, None] = "0032_state_corrections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_decisions" in inspector.get_table_names():
        return
    op.create_table(
        "signal_replay_decisions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(64), sa.ForeignKey("signal_replay_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("input_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("output_raw", sa.Text(), nullable=False, server_default=""),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_signal_replay_decisions_run_id", "signal_replay_decisions", ["run_id"])
    op.create_index(
        "ix_signal_replay_decisions_run_date",
        "signal_replay_decisions",
        ["run_id", "trade_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_signal_replay_decisions_run_date", table_name="signal_replay_decisions")
    op.drop_index("ix_signal_replay_decisions_run_id", table_name="signal_replay_decisions")
    op.drop_table("signal_replay_decisions")
