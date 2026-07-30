"""Append-only audit log for paper trade price corrections.

Revision ID: 0031_trade_price_corrections
Revises: 0030_business_segments
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0031_trade_price_corrections"
down_revision: Union[str, None] = "0030_business_segments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "trade_price_corrections" in inspector.get_table_names():
        return
    op.create_table(
        "trade_price_corrections",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("trade_id", sa.String(64), sa.ForeignKey("trade_records.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False),
        sa.Column("old_price", sa.Float(), nullable=False),
        sa.Column("new_price", sa.Float(), nullable=False),
        sa.Column("cash_diff", sa.Float(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator", sa.String(64), nullable=False, server_default="local"),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_trade_price_corrections_trade_id", "trade_price_corrections", ["trade_id"])
    op.create_index("ix_trade_price_corrections_created", "trade_price_corrections", ["created_at"])
    op.create_index(
        "uq_trade_price_corrections_idempotency",
        "trade_price_corrections",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_trade_price_corrections_idempotency", table_name="trade_price_corrections")
    op.drop_index("ix_trade_price_corrections_created", table_name="trade_price_corrections")
    op.drop_index("ix_trade_price_corrections_trade_id", table_name="trade_price_corrections")
    op.drop_table("trade_price_corrections")
