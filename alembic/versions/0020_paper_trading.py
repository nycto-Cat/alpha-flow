"""Paper trading accounts, fills, and daily equity snapshots.

Revision ID: 0020_paper_trading
Revises: 0019_stock_daily_fill_state
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020_paper_trading"
down_revision: Union[str, None] = "0019_stock_daily_fill_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_ACCOUNT_ID = "paper_default"
DEFAULT_INITIAL_CASH = 10000.0


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "trade_accounts" not in tables:
        op.create_table(
            "trade_accounts",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("type", sa.String(length=16), nullable=False, server_default="paper"),
            sa.Column("cash", sa.Float(), nullable=False, server_default="10000"),
            sa.Column("initial_cash", sa.Float(), nullable=False, server_default="10000"),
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
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )

    if "trade_records" not in tables:
        op.create_table(
            "trade_records",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column(
                "account_id",
                sa.String(length=64),
                sa.ForeignKey("trade_accounts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("symbol", sa.String(length=32), nullable=False),
            sa.Column("side", sa.String(length=8), nullable=False),
            sa.Column("price", sa.Float(), nullable=False),
            sa.Column("quantity", sa.Float(), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("commission", sa.Float(), nullable=False, server_default="0"),
            sa.Column("tax", sa.Float(), nullable=False, server_default="0"),
            sa.Column("trade_time", sa.DateTime(timezone=True), nullable=False),
            sa.Column("trade_date", sa.Date(), nullable=False),
            sa.Column("card_id", sa.String(length=64), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column(
                "meta",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
        )
        op.create_index(
            "ix_trade_records_account_date",
            "trade_records",
            ["account_id", "trade_date"],
        )
        op.create_index("ix_trade_records_symbol", "trade_records", ["symbol"])

    if "trade_account_daily" not in tables:
        op.create_table(
            "trade_account_daily",
            sa.Column("account_id", sa.String(length=64), primary_key=True),
            sa.Column("trade_date", sa.Date(), primary_key=True),
            sa.Column("cash", sa.Float(), nullable=False),
            sa.Column("market_value", sa.Float(), nullable=False, server_default="0"),
            sa.Column("total_assets", sa.Float(), nullable=False),
            sa.Column("daily_pnl", sa.Float(), nullable=False, server_default="0"),
            sa.Column("cumulative_return", sa.Float(), nullable=False, server_default="0"),
            sa.Column("hs300_close", sa.Float(), nullable=True),
            sa.Column("hs300_return", sa.Float(), nullable=True),
            sa.Column(
                "meta",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
        )

    # Seed default paper account; cash = initial - Σ(qty×cost) from existing positions
    conn = op.get_bind()
    exists = conn.execute(
        sa.text("SELECT 1 FROM trade_accounts WHERE id = :id"),
        {"id": DEFAULT_ACCOUNT_ID},
    ).scalar()
    if not exists:
        cost_sum = 0.0
        if "working_positions" in tables:
            row = conn.execute(
                sa.text(
                    "SELECT COALESCE(SUM(quantity * cost), 0) FROM working_positions"
                )
            ).scalar()
            cost_sum = float(row or 0)
        cash = max(0.0, DEFAULT_INITIAL_CASH - cost_sum)
        conn.execute(
            sa.text(
                "INSERT INTO trade_accounts (id, type, cash, initial_cash, meta) "
                "VALUES (:id, 'paper', :cash, :initial, '{}'::jsonb)"
            ),
            {
                "id": DEFAULT_ACCOUNT_ID,
                "cash": cash,
                "initial": DEFAULT_INITIAL_CASH,
            },
        )


def downgrade() -> None:
    op.drop_table("trade_account_daily")
    op.drop_index("ix_trade_records_symbol", table_name="trade_records")
    op.drop_index("ix_trade_records_account_date", table_name="trade_records")
    op.drop_table("trade_records")
    op.drop_table("trade_accounts")
