"""Add factor.origin + factor_mining_logs.

Revision ID: 0010_factor_mining
Revises: 0009_stock_org_map
Create Date: 2026-07-23
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_factor_mining"
down_revision: Union[str, None] = "0009_stock_org_map"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "factors",
        sa.Column("origin", sa.String(32), nullable=False, server_default="manual"),
    )
    op.create_index("ix_factors_origin", "factors", ["origin"])
    op.create_table(
        "factor_mining_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("expression", sa.Text(), nullable=False),
        sa.Column("expression_hash", sa.String(64), nullable=False),
        sa.Column("family", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("metrics", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("factor_id", sa.String(64), nullable=True),
        sa.Column("job_run_id", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_factor_mining_logs_hash", "factor_mining_logs", ["expression_hash"])
    op.create_index("ix_factor_mining_logs_job", "factor_mining_logs", ["job_run_id"])
    op.create_index("ix_factor_mining_logs_created", "factor_mining_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_factor_mining_logs_created", table_name="factor_mining_logs")
    op.drop_index("ix_factor_mining_logs_job", table_name="factor_mining_logs")
    op.drop_index("ix_factor_mining_logs_hash", table_name="factor_mining_logs")
    op.drop_table("factor_mining_logs")
    op.drop_index("ix_factors_origin", table_name="factors")
    op.drop_column("factors", "origin")
