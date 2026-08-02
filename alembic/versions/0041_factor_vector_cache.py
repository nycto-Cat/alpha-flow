"""Factor vector cache for mining dedup.

Revision ID: 0041_factor_vector_cache
Revises: 0040_factor_provenance
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041_factor_vector_cache"
down_revision: Union[str, None] = "0040_factor_provenance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "factor_vector_cache" in inspector.get_table_names():
        return
    op.create_table(
        "factor_vector_cache",
        sa.Column(
            "factor_id",
            sa.String(64),
            sa.ForeignKey("factors.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("vector_date", sa.String(16), nullable=False),
        sa.Column(
            "vec_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("factor_vector_cache")
