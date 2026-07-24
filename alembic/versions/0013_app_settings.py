"""App settings table for research eval window (hot-read).

Revision ID: 0013_app_settings
Revises: 0012_stock_daily_meta
Create Date: 2026-07-25
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_app_settings"
down_revision: Union[str, None] = "0012_stock_daily_meta"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=128), primary_key=True),
        sa.Column(
            "value",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("group", sa.String(length=64), nullable=False, server_default="general"),
        sa.Column("label", sa.String(length=256), nullable=False, server_default=""),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_app_settings_group", "app_settings", ["group"])


def downgrade() -> None:
    op.drop_index("ix_app_settings_group", table_name="app_settings")
    op.drop_table("app_settings")
