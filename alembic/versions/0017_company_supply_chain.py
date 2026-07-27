"""Company supply-chain facts table.

Revision ID: 0017_company_supply_chain
Revises: 0016_stock_minute_bars
Create Date: 2026-07-27
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017_company_supply_chain"
down_revision: Union[str, None] = "0016_stock_minute_bars"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "company_supply_chain" in inspector.get_table_names():
        return
    op.create_table(
        "company_supply_chain",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("symbol", sa.String(length=16), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("counterparty", sa.String(length=64), nullable=False),
        sa.Column("counterparty_symbol", sa.String(length=16), nullable=True),
        sa.Column("relation_type", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("share_of_counterparty", sa.String(length=32), nullable=True),
        sa.Column("share_of_revenue", sa.String(length=32), nullable=True),
        sa.Column("business_desc", sa.Text(), nullable=True),
        sa.Column("period", sa.String(length=16), nullable=True),
        sa.Column("quality", sa.String(length=16), nullable=False, server_default="research_est"),
        sa.Column("evidence_text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.6"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_company_supply_chain_symbol_status",
        "company_supply_chain",
        ["symbol", "status"],
    )
    op.create_index(
        "ix_company_supply_chain_counterparty",
        "company_supply_chain",
        ["counterparty"],
    )


def downgrade() -> None:
    op.drop_index("ix_company_supply_chain_counterparty", table_name="company_supply_chain")
    op.drop_index("ix_company_supply_chain_symbol_status", table_name="company_supply_chain")
    op.drop_table("company_supply_chain")
