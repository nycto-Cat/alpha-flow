"""Daily WeChat commentary publish runs.

Revision ID: 0043_publish_runs
Revises: 0042_job_run_logs_run_id
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0043_publish_runs"
down_revision: Union[str, None] = "0042_job_run_logs_run_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "publish_runs" not in tables:
        op.create_table(
            "publish_runs",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("pub_date", sa.Date(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
            sa.Column("publish_mode", sa.String(length=16), nullable=True),
            sa.Column("title", sa.String(length=256), nullable=True),
            sa.Column("article_md", sa.Text(), nullable=True),
            sa.Column("article_html", sa.Text(), nullable=True),
            sa.Column("draft_id", sa.String(length=128), nullable=True),
            sa.Column("publish_id", sa.String(length=128), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )
        op.create_index("ix_publish_runs_pub_date", "publish_runs", ["pub_date"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "publish_runs" in tables:
        indexes = {idx["name"] for idx in inspector.get_indexes("publish_runs")}
        if "ix_publish_runs_pub_date" in indexes:
            op.drop_index("ix_publish_runs_pub_date", table_name="publish_runs")
        op.drop_table("publish_runs")
