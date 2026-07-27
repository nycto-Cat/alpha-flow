"""T+1 prediction walk-forward replay tables.

Revision ID: 0018_prediction_replay
Revises: 0017_company_supply_chain
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_prediction_replay"
down_revision: Union[str, None] = "0017_company_supply_chain"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "prediction_replay_runs" not in tables:
        op.create_table(
            "prediction_replay_runs",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("start_date", sa.String(length=16), nullable=False),
            sa.Column("end_date", sa.String(length=16), nullable=False),
            sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("ab_label", sa.String(length=64), nullable=True),
            sa.Column("ab_group_id", sa.String(length=64), nullable=True),
            sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="done"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        )
        op.create_index("ix_prediction_replay_runs_ab_group_id", "prediction_replay_runs", ["ab_group_id"])

    if "prediction_replay_daily" not in tables:
        op.create_table(
            "prediction_replay_daily",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("run_id", sa.String(length=64), sa.ForeignKey("prediction_replay_runs.id", ondelete="CASCADE"), nullable=False),
            sa.Column("trade_date", sa.String(length=16), nullable=False),
            sa.Column("ic", sa.Float(), nullable=True),
            sa.Column("top20_ret", sa.Float(), nullable=True),
            sa.Column("bench_ret", sa.Float(), nullable=True),
            sa.Column("hit", sa.Float(), nullable=True),
            sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.UniqueConstraint("run_id", "trade_date", name="uq_prediction_replay_daily_run_date"),
        )
        op.create_index(
            "ix_prediction_replay_daily_run_date",
            "prediction_replay_daily",
            ["run_id", "trade_date"],
        )


def downgrade() -> None:
    op.drop_index("ix_prediction_replay_daily_run_date", table_name="prediction_replay_daily")
    op.drop_table("prediction_replay_daily")
    op.drop_index("ix_prediction_replay_runs_ab_group_id", table_name="prediction_replay_runs")
    op.drop_table("prediction_replay_runs")
