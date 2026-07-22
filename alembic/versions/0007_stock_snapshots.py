"""Add stock_snapshots for full A-share market board (行情中心).

Revision ID: 0007_stock_snapshots
Revises: 0006_job_push_mode
Create Date: 2026-07-22
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_stock_snapshots"
down_revision: Union[str, None] = "0006_job_push_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "stock_snapshots",
        sa.Column("symbol", sa.String(16), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, server_default=""),
        sa.Column("latest", sa.Float(), nullable=True),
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
        sa.Column("snapshot_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(128), nullable=False, server_default="akshare.spot_em"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_stock_snapshots_name", "stock_snapshots", ["name"])
    op.create_index("ix_stock_snapshots_industry", "stock_snapshots", ["industry"])
    op.create_index("ix_stock_snapshots_change_pct", "stock_snapshots", ["change_pct"])
    op.create_index("ix_stock_snapshots_turnover_rate", "stock_snapshots", ["turnover_rate"])
    op.create_index("ix_stock_snapshots_total_market_cap", "stock_snapshots", ["total_market_cap"])
    op.create_index("ix_stock_snapshots_pe", "stock_snapshots", ["pe"])
    op.create_index("ix_stock_snapshots_pb", "stock_snapshots", ["pb"])
    op.create_index(
        "ix_stock_snapshots_snapshot_time",
        "stock_snapshots",
        [sa.text("snapshot_time DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_stock_snapshots_snapshot_time", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_pb", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_pe", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_total_market_cap", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_turnover_rate", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_change_pct", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_industry", table_name="stock_snapshots")
    op.drop_index("ix_stock_snapshots_name", table_name="stock_snapshots")
    op.drop_table("stock_snapshots")
