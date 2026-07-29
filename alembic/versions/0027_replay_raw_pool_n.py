"""Add raw_pool_n to signal_replay_daily.

Revision ID: 0027_replay_raw_pool_n
Revises: 0026_replay_affordable
Create Date: 2026-07-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027_replay_raw_pool_n"
down_revision: Union[str, None] = "0026_replay_affordable"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "raw_pool_n" not in cols:
        op.add_column(
            "signal_replay_daily",
            sa.Column("raw_pool_n", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "raw_pool_n" in cols:
        op.drop_column("signal_replay_daily", "raw_pool_n")
