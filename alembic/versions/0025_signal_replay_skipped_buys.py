"""Add skipped_buys to signal_replay_daily.

Revision ID: 0025_signal_replay_skipped_buys
Revises: 0024_signal_replay
Create Date: 2026-07-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025_signal_replay_skipped_buys"
down_revision: Union[str, None] = "0024_signal_replay"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "skipped_buys" not in cols:
        op.add_column(
            "signal_replay_daily",
            sa.Column(
                "skipped_buys",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "skipped_buys" in cols:
        op.drop_column("signal_replay_daily", "skipped_buys")
