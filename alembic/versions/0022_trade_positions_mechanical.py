"""Trade positions by account + mechanical baseline account.

Revision ID: 0022_trade_positions_mechanical
Revises: 0021_auto_trade_logs
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022_trade_positions_mechanical"
down_revision: Union[str, None] = "0021_auto_trade_logs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_ACCOUNT = "paper_default"
MECH_ACCOUNT = "paper_mechanical"
INITIAL_CASH = 10000.0


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "trade_positions" not in tables:
        op.create_table(
            "trade_positions",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column(
                "account_id",
                sa.String(length=64),
                sa.ForeignKey("trade_accounts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("symbol", sa.String(length=32), nullable=False),
            sa.Column("quantity", sa.Float(), nullable=False, server_default="0"),
            sa.Column("cost", sa.Float(), nullable=False, server_default="0"),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column(
                "meta",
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
            sa.UniqueConstraint("account_id", "symbol", name="uq_trade_positions_account_symbol"),
        )
        op.create_index("ix_trade_positions_account_id", "trade_positions", ["account_id"])
        op.create_index("ix_trade_positions_symbol", "trade_positions", ["symbol"])

    # Seed default account if missing
    op.execute(
        sa.text(
            """
            INSERT INTO trade_accounts (id, type, cash, initial_cash, meta)
            VALUES (:id, 'paper', :cash, :cash, CAST(:meta AS jsonb))
            ON CONFLICT (id) DO NOTHING
            """
        ).bindparams(
            id=DEFAULT_ACCOUNT,
            cash=INITIAL_CASH,
            meta='{"name": "Agent 模拟盘"}',
        )
    )

    # Seed mechanical baseline account
    op.execute(
        sa.text(
            """
            INSERT INTO trade_accounts (id, type, cash, initial_cash, meta)
            VALUES (:id, 'paper', :cash, :cash, CAST(:meta AS jsonb))
            ON CONFLICT (id) DO NOTHING
            """
        ).bindparams(
            id=MECH_ACCOUNT,
            cash=INITIAL_CASH,
            meta='{"name": "机械基准", "role": "mechanical_baseline"}',
        )
    )

    # Migrate legacy working_positions → paper_default trade_positions (once)
    if "working_positions" in tables:
        op.execute(
            sa.text(
                """
                INSERT INTO trade_positions (id, account_id, symbol, quantity, cost, notes, meta, updated_at)
                SELECT
                    wp.id,
                    :aid,
                    wp.symbol,
                    wp.quantity,
                    wp.cost,
                    wp.notes,
                    COALESCE(wp.meta, '{}'::jsonb) || jsonb_build_object('migrated_from', 'working_positions'),
                    wp.updated_at
                FROM working_positions wp
                WHERE NOT EXISTS (
                    SELECT 1 FROM trade_positions tp
                    WHERE tp.account_id = :aid AND tp.symbol = wp.symbol
                )
                """
            ).bindparams(aid=DEFAULT_ACCOUNT)
        )


def downgrade() -> None:
    op.drop_index("ix_trade_positions_symbol", table_name="trade_positions")
    op.drop_index("ix_trade_positions_account_id", table_name="trade_positions")
    op.drop_table("trade_positions")
