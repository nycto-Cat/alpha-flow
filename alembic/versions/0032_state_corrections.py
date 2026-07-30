"""Append-only audit log for paper state corrections (cost / cash).

Revision ID: 0032_state_corrections
Revises: 0031_trade_price_corrections
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0032_state_corrections"
down_revision: Union[str, None] = "0031_trade_price_corrections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "state_corrections" in inspector.get_table_names():
        return
    op.create_table(
        "state_corrections",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("old_value", sa.Float(), nullable=False),
        sa.Column("new_value", sa.Float(), nullable=False),
        sa.Column("diff", sa.Float(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator", sa.String(64), nullable=False, server_default="local"),
        sa.Column("meta", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_state_corrections_account_id", "state_corrections", ["account_id"])
    op.create_index("ix_state_corrections_created", "state_corrections", ["created_at"])
    op.create_index("ix_state_corrections_type", "state_corrections", ["type"])


def downgrade() -> None:
    op.drop_index("ix_state_corrections_type", table_name="state_corrections")
    op.drop_index("ix_state_corrections_created", table_name="state_corrections")
    op.drop_index("ix_state_corrections_account_id", table_name="state_corrections")
    op.drop_table("state_corrections")
