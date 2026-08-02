"""Repair: create agent_predictions if alembic was stamped past 0034 without the table.

Revision ID: 0036_agent_predictions_repair
Revises: 0035_monitors_recovery
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036_agent_predictions_repair"
down_revision: Union[str, None] = "0035_monitors_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "agent_predictions" in inspector.get_table_names():
        return
    op.create_table(
        "agent_predictions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("predict_date", sa.Date(), nullable=False),
        sa.Column("target_date", sa.Date(), nullable=True),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("name", sa.String(64), nullable=True),
        sa.Column("direction", sa.String(16), nullable=False, server_default="long"),
        sa.Column("horizon", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source", sa.String(64), nullable=False, server_default="composite"),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("price_at_predict", sa.Float(), nullable=True),
        sa.Column("support_5d", sa.Float(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("top_factors", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("ret_t1", sa.Float(), nullable=True),
        sa.Column("ret_t5", sa.Float(), nullable=True),
        sa.Column("hit_t1", sa.Boolean(), nullable=True),
        sa.Column("hit_t5", sa.Boolean(), nullable=True),
        sa.Column("meta", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "predict_date",
            "symbol",
            "horizon",
            "source",
            name="uq_agent_predictions_pred_sym_hz_src",
        ),
    )
    op.create_index("ix_agent_predictions_predict_date", "agent_predictions", ["predict_date"])
    op.create_index("ix_agent_predictions_symbol", "agent_predictions", ["symbol"])
    op.create_index(
        "ix_agent_predictions_predict_date_symbol",
        "agent_predictions",
        ["predict_date", "symbol"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "agent_predictions" not in inspector.get_table_names():
        return
    op.drop_index("ix_agent_predictions_predict_date_symbol", table_name="agent_predictions")
    op.drop_index("ix_agent_predictions_symbol", table_name="agent_predictions")
    op.drop_index("ix_agent_predictions_predict_date", table_name="agent_predictions")
    op.drop_table("agent_predictions")
