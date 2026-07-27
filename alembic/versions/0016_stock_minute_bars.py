"""Stock minute bars table (5/30/60m) + backfill progress.

Revision ID: 0016_stock_minute_bars
Revises: 0015_factor_eval_nullable_ic
Create Date: 2026-07-27
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_stock_minute_bars"
down_revision: Union[str, None] = "0015_factor_eval_nullable_ic"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "stock_minute_bars" not in tables:
        op.create_table(
            "stock_minute_bars",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("symbol", sa.String(length=16), nullable=False),
            sa.Column("period", sa.String(length=4), nullable=False),
            sa.Column("ts", sa.DateTime(), nullable=False),
            sa.Column("open", sa.Float(), nullable=False),
            sa.Column("high", sa.Float(), nullable=False),
            sa.Column("low", sa.Float(), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("amount", sa.Float(), nullable=True),
            sa.Column("source", sa.String(length=32), nullable=False, server_default=""),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("symbol", "period", "ts", name="uq_stock_minute_bars_sym_period_ts"),
        )
        op.execute(
            "CREATE INDEX ix_stock_minute_bars_sym_period_ts "
            "ON stock_minute_bars (symbol, period, ts DESC)"
        )
        # BRIN on ts: append-only time series — much smaller than B-tree for range scans
        op.execute(
            "CREATE INDEX ix_stock_minute_bars_ts_brin ON stock_minute_bars USING brin (ts)"
        )

    if "minute_bars_backfill_progress" not in tables:
        op.create_table(
            "minute_bars_backfill_progress",
            sa.Column("symbol", sa.String(length=16), nullable=False),
            sa.Column("period", sa.String(length=4), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column(
                "detail",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint("symbol", "period", name="pk_minute_bars_backfill_progress"),
        )


def downgrade() -> None:
    op.drop_table("minute_bars_backfill_progress")
    op.execute("DROP INDEX IF EXISTS ix_stock_minute_bars_ts_brin")
    op.drop_index("ix_stock_minute_bars_sym_period_ts", table_name="stock_minute_bars")
    op.drop_table("stock_minute_bars")
