"""Paper trading reset archives (generation snapshots).

Revision ID: 0038_paper_reset_archives
Revises: 0037_agent_predictions_regime
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0038_paper_reset_archives"
down_revision: Union[str, None] = "0037_agent_predictions_regime"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "paper_reset_archives" in inspector.get_table_names():
        return
    op.create_table(
        "paper_reset_archives",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator", sa.String(64), nullable=False, server_default="local"),
        sa.Column("initial_cash", sa.Float(), nullable=False),
        sa.Column("final_cash", sa.Float(), nullable=False),
        sa.Column("final_total_assets", sa.Float(), nullable=True),
        sa.Column("trades_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "snapshot",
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
    )
    op.create_index("ix_paper_reset_archives_account_id", "paper_reset_archives", ["account_id"])
    op.create_index(
        "ix_paper_reset_archives_account_generation",
        "paper_reset_archives",
        ["account_id", "generation"],
    )


def downgrade() -> None:
    op.drop_index("ix_paper_reset_archives_account_generation", table_name="paper_reset_archives")
    op.drop_index("ix_paper_reset_archives_account_id", table_name="paper_reset_archives")
    op.drop_table("paper_reset_archives")
