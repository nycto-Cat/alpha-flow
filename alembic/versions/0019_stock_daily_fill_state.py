"""Add stock_daily_fill_state for no_data skip list.

Revision ID: 0019_stock_daily_fill_state
Revises: 0018_prediction_replay
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019_stock_daily_fill_state"
down_revision: Union[str, None] = "0018_prediction_replay"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "stock_daily_fill_state" in tables:
        return
    op.create_table(
        "stock_daily_fill_state",
        sa.Column("symbol", sa.String(length=16), primary_key=True),
        sa.Column("window", sa.String(length=64), primary_key=True),
        sa.Column("verdict", sa.String(length=32), nullable=False, server_default="no_data"),
        sa.Column("reason", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recheck_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index(
        "ix_stock_daily_fill_state_recheck",
        "stock_daily_fill_state",
        ["recheck_after"],
    )


def downgrade() -> None:
    op.drop_index("ix_stock_daily_fill_state_recheck", table_name="stock_daily_fill_state")
    op.drop_table("stock_daily_fill_state")
