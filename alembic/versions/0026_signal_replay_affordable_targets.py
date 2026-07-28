"""Add skipped_unaffordable, unfilled_slots, meta to signal_replay_daily.

Revision ID: 0026_replay_affordable
Revises: 0025_signal_replay_skipped_buys
Create Date: 2026-07-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026_replay_affordable"
down_revision: Union[str, None] = "0025_signal_replay_skipped_buys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "skipped_unaffordable" not in cols:
        op.add_column(
            "signal_replay_daily",
            sa.Column(
                "skipped_unaffordable",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        )
    if "unfilled_slots" not in cols:
        op.add_column(
            "signal_replay_daily",
            sa.Column("unfilled_slots", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
    if "meta" not in cols:
        op.add_column(
            "signal_replay_daily",
            sa.Column(
                "meta",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_daily" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("signal_replay_daily")}
    if "meta" in cols:
        op.drop_column("signal_replay_daily", "meta")
    if "unfilled_slots" in cols:
        op.drop_column("signal_replay_daily", "unfilled_slots")
    if "skipped_unaffordable" in cols:
        op.drop_column("signal_replay_daily", "skipped_unaffordable")
