"""Scheduler / proactive messages schema (M5).

Revision ID: 0004_scheduler
Revises: 0003_memory
Create Date: 2026-07-21
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_scheduler"
down_revision: Union[str, None] = "0003_memory"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "scheduled_jobs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("cron", sa.String(128), nullable=False),
        sa.Column("role_id", sa.String(64), nullable=False, server_default="strategy_manager"),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("handler", sa.String(128), nullable=False, server_default="custom"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("builtin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("last_status", sa.String(32), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )

    op.create_table(
        "job_run_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index("ix_job_run_logs_job_id", "job_run_logs", ["job_id"])
    op.create_index("ix_job_run_logs_created_at", "job_run_logs", [sa.text("created_at DESC")])

    op.create_table(
        "proactive_messages",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("job_id", sa.String(64), nullable=True),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("role_id", sa.String(64), nullable=False, server_default="strategy_manager"),
        sa.Column("read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("block_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )
    op.create_index("ix_proactive_messages_job_id", "proactive_messages", ["job_id"])
    op.create_index(
        "ix_proactive_messages_created_at", "proactive_messages", [sa.text("created_at DESC")]
    )

    op.create_table(
        "data_source_status",
        sa.Column("source", sa.String(128), primary_key=True),
        sa.Column("category", sa.String(64), nullable=False, server_default="quote"),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_data_asof", sa.DateTime(timezone=True), nullable=True),
        sa.Column("threshold_min", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("status", sa.String(32), nullable=False, server_default="fresh"),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("NOW()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("data_source_status")
    op.drop_index("ix_proactive_messages_created_at", table_name="proactive_messages")
    op.drop_index("ix_proactive_messages_job_id", table_name="proactive_messages")
    op.drop_table("proactive_messages")
    op.drop_index("ix_job_run_logs_created_at", table_name="job_run_logs")
    op.drop_index("ix_job_run_logs_job_id", table_name="job_run_logs")
    op.drop_table("job_run_logs")
    op.drop_table("scheduled_jobs")
