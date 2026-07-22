"""Add stock_daily EOD board archive (收盘快照归档).

Revision ID: 0008_stock_daily
Revises: 0007_stock_snapshots
Create Date: 2026-07-22
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_stock_daily"
down_revision: Union[str, None] = "0007_stock_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "stock_daily",
        sa.Column("symbol", sa.String(16), primary_key=True, nullable=False),
        sa.Column("trade_date", sa.Date(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(64), nullable=False, server_default=""),
        sa.Column("close", sa.Float(), nullable=True),
        sa.Column("change_pct", sa.Float(), nullable=True),
        sa.Column("volume", sa.Float(), nullable=True),
        sa.Column("turnover", sa.Float(), nullable=True),
        sa.Column("turnover_rate", sa.Float(), nullable=True),
        sa.Column("volume_ratio", sa.Float(), nullable=True),
        sa.Column("pe", sa.Float(), nullable=True),
        sa.Column("pb", sa.Float(), nullable=True),
        sa.Column("total_market_cap", sa.Float(), nullable=True),
        sa.Column("circ_market_cap", sa.Float(), nullable=True),
        sa.Column("industry", sa.String(64), nullable=False, server_default=""),
        sa.Column("source", sa.String(128), nullable=False, server_default="akshare.spot_em.close"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_stock_daily_trade_date", "stock_daily", [sa.text("trade_date DESC")])
    op.create_index("ix_stock_daily_change_pct", "stock_daily", ["change_pct"])
    op.create_index("ix_stock_daily_industry", "stock_daily", ["industry"])
    op.create_index("ix_stock_daily_turnover_rate", "stock_daily", ["turnover_rate"])
    op.create_index("ix_stock_daily_total_market_cap", "stock_daily", ["total_market_cap"])
    op.create_index("ix_stock_daily_pe", "stock_daily", ["pe"])


def downgrade() -> None:
    op.drop_index("ix_stock_daily_pe", table_name="stock_daily")
    op.drop_index("ix_stock_daily_total_market_cap", table_name="stock_daily")
    op.drop_index("ix_stock_daily_turnover_rate", table_name="stock_daily")
    op.drop_index("ix_stock_daily_industry", table_name="stock_daily")
    op.drop_index("ix_stock_daily_change_pct", table_name="stock_daily")
    op.drop_index("ix_stock_daily_trade_date", table_name="stock_daily")
    op.drop_table("stock_daily")
