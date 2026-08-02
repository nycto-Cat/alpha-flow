"""Monitors + recovery issues + job run log recovery fields (v1.1 compat shim on v1.0).

Revision ID: 0035_monitors_recovery
Revises: 0034_agent_predictions

Same revision id as v1.1 so DBs stamped at 0035 after v1.1 trials still resolve on v1.0.
Upgrade is idempotent (skip existing tables/columns).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_monitors_recovery"
down_revision: Union[str, None] = "0034_agent_predictions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    names = set(inspector.get_table_names())

    if "monitors" not in names:
        op.create_table(
            "monitors",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("check_type", sa.String(64), nullable=False),
            sa.Column("params", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("check_interval_sec", sa.Integer(), nullable=False, server_default="300"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="24"),
            sa.Column("timeout_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("recovery_policy", sa.String(32), nullable=False, server_default="create_recovery_issue"),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("on_success_action", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("last_result", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )
        op.create_index("ix_monitors_status_next_check", "monitors", ["status", "next_check_at"])

    if "recovery_issues" not in names:
        op.create_table(
            "recovery_issues",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("source_task", sa.String(64), nullable=False),
            sa.Column("source_handler", sa.String(128), nullable=True),
            sa.Column("error_summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("suggested_action", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="open"),
            sa.Column("failure_class", sa.String(32), nullable=False, server_default="unknown"),
            sa.Column("escalated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("meta", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_recovery_issues_status_created", "recovery_issues", ["status", "created_at"])

    cols = {c["name"] for c in inspector.get_columns("job_run_logs")} if "job_run_logs" in names else set()
    if "attempt" not in cols:
        op.add_column("job_run_logs", sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"))
    if "scheduled_retry_at" not in cols:
        op.add_column("job_run_logs", sa.Column("scheduled_retry_at", sa.DateTime(timezone=True), nullable=True))
    if "failure_class" not in cols:
        op.add_column("job_run_logs", sa.Column("failure_class", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("job_run_logs", "failure_class")
    op.drop_column("job_run_logs", "scheduled_retry_at")
    op.drop_column("job_run_logs", "attempt")
    op.drop_index("ix_recovery_issues_status_created", table_name="recovery_issues")
    op.drop_table("recovery_issues")
    op.drop_index("ix_monitors_status_next_check", table_name="monitors")
    op.drop_table("monitors")
