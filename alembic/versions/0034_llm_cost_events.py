"""LLM cost events + tool scope violation audit.

Revision ID: 0034_llm_cost_events
Revises: 0033_signal_replay_decisions
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_llm_cost_events"
down_revision: Union[str, None] = "0033_signal_replay_decisions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    names = set(inspector.get_table_names())
    if "llm_cost_events" not in names:
        op.create_table(
            "llm_cost_events",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("agent", sa.String(64), nullable=False, server_default=""),
            sa.Column("task_type", sa.String(32), nullable=False, server_default="other"),
            sa.Column("run_id", sa.String(64), nullable=True),
            sa.Column("model", sa.String(128), nullable=False, server_default=""),
            sa.Column("provider", sa.String(32), nullable=False, server_default="local_vllm"),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cached_tokens", sa.Integer(), nullable=True),
            sa.Column("estimated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("cost_yuan", sa.Float(), nullable=True),
            sa.Column("latency_ms", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="ok"),
            sa.Column("meta", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )
        op.create_index("ix_llm_cost_events_created_at", "llm_cost_events", ["created_at"])
        op.create_index(
            "ix_llm_cost_events_agent_task_type",
            "llm_cost_events",
            ["agent", "task_type"],
        )
    if "scope_violations" not in names:
        op.create_table(
            "scope_violations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("agent", sa.String(64), nullable=False),
            sa.Column("tool", sa.String(128), nullable=False),
            sa.Column("required_scope", sa.String(32), nullable=False),
            sa.Column("role_scopes", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )
        op.create_index("ix_scope_violations_created_at", "scope_violations", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_scope_violations_created_at", table_name="scope_violations")
    op.drop_table("scope_violations")
    op.drop_index("ix_llm_cost_events_agent_task_type", table_name="llm_cost_events")
    op.drop_index("ix_llm_cost_events_created_at", table_name="llm_cost_events")
    op.drop_table("llm_cost_events")
