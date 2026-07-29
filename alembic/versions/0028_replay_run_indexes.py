"""Alembic indexes for signal replay list/status queries.

Revision ID: 0028_replay_run_indexes
Revises: 0027_replay_raw_pool_n
Create Date: 2026-07-29
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0028_replay_run_indexes"
down_revision: Union[str, None] = "0027_replay_raw_pool_n"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_runs" not in inspector.get_table_names():
        return
    existing = {idx["name"] for idx in inspector.get_indexes("signal_replay_runs")}
    if "ix_signal_replay_runs_status" not in existing:
        op.create_index("ix_signal_replay_runs_status", "signal_replay_runs", ["status"])
    if "ix_signal_replay_runs_created_at" not in existing:
        op.create_index(
            "ix_signal_replay_runs_created_at",
            "signal_replay_runs",
            ["created_at"],
            postgresql_ops={"created_at": "DESC"},
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "signal_replay_runs" not in inspector.get_table_names():
        return
    existing = {idx["name"] for idx in inspector.get_indexes("signal_replay_runs")}
    if "ix_signal_replay_runs_created_at" in existing:
        op.drop_index("ix_signal_replay_runs_created_at", table_name="signal_replay_runs")
    if "ix_signal_replay_runs_status" in existing:
        op.drop_index("ix_signal_replay_runs_status", table_name="signal_replay_runs")
