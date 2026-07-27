"""Factor weights history table.

Revision ID: 0023_factor_weights
Revises: 0022_trade_positions_mechanical
Create Date: 2026-07-28
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023_factor_weights"
down_revision: Union[str, None] = "0022_trade_positions_mechanical"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "factor_weights" in tables:
        return
    op.create_table(
        "factor_weights",
        sa.Column("factor_id", sa.String(length=64), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("base_weight", sa.Float(), nullable=False, server_default="0"),
        sa.Column("outcome_multiplier", sa.Float(), nullable=False, server_default="1"),
        sa.Column("final_weight", sa.Float(), nullable=False, server_default="0"),
        sa.Column("n_evals", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("n_cards", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_rate", sa.Float(), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.ForeignKeyConstraint(["factor_id"], ["factors.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("factor_id", "computed_at"),
    )
    op.create_index(
        "ix_factor_weights_factor_computed",
        "factor_weights",
        ["factor_id", "computed_at"],
        postgresql_ops={"computed_at": "DESC"},
    )


def downgrade() -> None:
    op.drop_index("ix_factor_weights_factor_computed", table_name="factor_weights")
    op.drop_table("factor_weights")
