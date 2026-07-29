"""Alembic: precomputed factor cross-section values for replay/composite.

Revision ID: 0029_factor_cross_section_values
Revises: 0028_replay_run_indexes
Create Date: 2026-07-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0029_factor_cross_section_values"
down_revision: Union[str, None] = "0028_replay_run_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "factor_cross_section_values" in inspector.get_table_names():
        return
    op.create_table(
        "factor_cross_section_values",
        sa.Column("factor_id", sa.String(64), sa.ForeignKey("factors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("universe", sa.String(32), nullable=False, server_default="csi300"),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("factor_id", "trade_date", "universe", "symbol"),
    )
    op.create_index(
        "ix_fcsv_trade_date_universe",
        "factor_cross_section_values",
        ["trade_date", "universe"],
    )
    op.create_index(
        "ix_fcsv_factor_trade_date",
        "factor_cross_section_values",
        ["factor_id", "trade_date"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "factor_cross_section_values" not in inspector.get_table_names():
        return
    op.drop_index("ix_fcsv_factor_trade_date", table_name="factor_cross_section_values")
    op.drop_index("ix_fcsv_trade_date_universe", table_name="factor_cross_section_values")
    op.drop_table("factor_cross_section_values")
