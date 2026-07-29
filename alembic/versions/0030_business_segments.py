"""Alembic: business segment revenue breakdown per report period.

Revision ID: 0030_business_segments
Revises: 0029_factor_cross_section_values
Create Date: 2026-07-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0030_business_segments"
down_revision: Union[str, None] = "0029_factor_cross_section_values"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "business_segments" in inspector.get_table_names():
        return
    op.create_table(
        "business_segments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("report_period", sa.Date(), nullable=False),
        sa.Column("segment_type", sa.String(16), nullable=False),
        sa.Column("segment_name", sa.String(256), nullable=False),
        sa.Column("revenue", sa.Float(), nullable=True),
        sa.Column("revenue_pct", sa.Float(), nullable=True),
        sa.Column("gross_margin", sa.Float(), nullable=True),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("meta", sa.dialects.postgresql.JSONB(), nullable=False, server_default="{}"),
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
        sa.UniqueConstraint(
            "symbol",
            "report_period",
            "segment_type",
            "segment_name",
            "source",
            name="uq_business_segments_key",
        ),
    )
    op.create_index("ix_business_segments_symbol_period", "business_segments", ["symbol", "report_period"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "business_segments" not in inspector.get_table_names():
        return
    op.drop_index("ix_business_segments_symbol_period", table_name="business_segments")
    op.drop_table("business_segments")
