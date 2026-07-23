"""Add stock_org_map for cninfo orgId cache.

Revision ID: 0009_stock_org_map
Revises: 0008_stock_daily
Create Date: 2026-07-23
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_stock_org_map"
down_revision: Union[str, None] = "0008_stock_daily"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "stock_org_map",
        sa.Column("symbol", sa.String(16), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False, server_default=""),
        sa.Column("market", sa.String(16), nullable=False, server_default=""),
        sa.Column("source", sa.String(64), nullable=False, server_default="cninfo.topSearch"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_stock_org_map_org_id", "stock_org_map", ["org_id"])


def downgrade() -> None:
    op.drop_index("ix_stock_org_map_org_id", table_name="stock_org_map")
    op.drop_table("stock_org_map")
