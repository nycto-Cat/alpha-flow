"""Paper trading reset archives (generation snapshots).

Revision ID: 0039_replay_agent_decisions
Revises: 0038_paper_reset_archives
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039_replay_agent_decisions"
down_revision: Union[str, None] = "0038_paper_reset_archives"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "replay_agent_decisions" in inspector.get_table_names():
        return
    op.create_table(
        "replay_agent_decisions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(64),
            sa.ForeignKey("prediction_replay_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("trade_date", sa.String(16), nullable=False),
        sa.Column("prompt_hash", sa.String(64), nullable=False),
        sa.Column("raw_response", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "parsed",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("fallback", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("context_coverage", sa.Float(), nullable=True),
        sa.Column(
            "meta",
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
    op.create_index("ix_replay_agent_decisions_run_id", "replay_agent_decisions", ["run_id"])
    op.create_index(
        "ix_replay_agent_decisions_run_date",
        "replay_agent_decisions",
        ["run_id", "trade_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_replay_agent_decisions_run_date", table_name="replay_agent_decisions")
    op.drop_index("ix_replay_agent_decisions_run_id", table_name="replay_agent_decisions")
    op.drop_table("replay_agent_decisions")
