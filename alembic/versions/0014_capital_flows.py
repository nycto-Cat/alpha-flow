"""Capital flows pool table (stock/industry/board/market/external).

Revision ID: 0014_capital_flows
Revises: 0013_app_settings
Create Date: 2026-07-27
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_capital_flows"
down_revision: Union[str, None] = "0013_app_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "capital_flows" in inspector.get_table_names():
        return
    op.create_table(
        "capital_flows",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_key", sa.String(length=128), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("net_inflow", sa.Float(), nullable=False),
        sa.Column("main_net_inflow", sa.Float(), nullable=True),
        sa.Column("est_net_inflow", sa.Float(), nullable=True),
        sa.Column("gross_inflow", sa.Float(), nullable=True),
        sa.Column("gross_outflow", sa.Float(), nullable=True),
        sa.Column("amount", sa.Float(), nullable=True),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False, server_default=""),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope", "scope_key", "trade_date", name="uq_capital_flows_scope_key_date"),
    )
    op.create_index("ix_capital_flows_scope_trade_date", "capital_flows", ["scope", "trade_date"])
    op.create_index("ix_capital_flows_scope_key_trade_date", "capital_flows", ["scope_key", "trade_date"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "capital_flows" not in inspector.get_table_names():
        return
    op.drop_index("ix_capital_flows_scope_key_trade_date", table_name="capital_flows")
    op.drop_index("ix_capital_flows_scope_trade_date", table_name="capital_flows")
    op.drop_table("capital_flows")
