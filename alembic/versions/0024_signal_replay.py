"""Signal-layer replay runs + daily equity.

Revision ID: 0024_signal_replay
Revises: 0023_factor_weights
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024_signal_replay"
down_revision: Union[str, None] = "0023_factor_weights"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "signal_replay_runs" not in tables:
        op.create_table(
            "signal_replay_runs",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
            sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        )

    if "signal_replay_daily" not in tables:
        op.create_table(
            "signal_replay_daily",
            sa.Column("run_id", sa.String(length=64), sa.ForeignKey("signal_replay_runs.id", ondelete="CASCADE"), nullable=False),
            sa.Column("trade_date", sa.Date(), nullable=False),
            sa.Column("equity", sa.Float(), nullable=False),
            sa.Column("cash", sa.Float(), nullable=False),
            sa.Column("positions", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
            sa.Column("trades", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
            sa.Column("pool", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
            sa.PrimaryKeyConstraint("run_id", "trade_date", name="pk_signal_replay_daily"),
        )
        op.create_index(
            "ix_signal_replay_daily_run_date",
            "signal_replay_daily",
            ["run_id", "trade_date"],
        )


def downgrade() -> None:
    op.drop_index("ix_signal_replay_daily_run_date", table_name="signal_replay_daily")
    op.drop_table("signal_replay_daily")
    op.drop_table("signal_replay_runs")
