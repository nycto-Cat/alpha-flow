"""Add run_id to job_run_logs for per-run correlation.

Revision ID: 0042_job_run_logs_run_id
Revises: 0041_factor_vector_cache
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0042_job_run_logs_run_id"
down_revision: Union[str, None] = "0041_factor_vector_cache"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("job_run_logs")}
    if "run_id" not in cols:
        op.add_column("job_run_logs", sa.Column("run_id", sa.String(64), nullable=True))
    indexes = {idx["name"] for idx in inspector.get_indexes("job_run_logs")}
    if "ix_job_run_logs_job_run" not in indexes:
        op.create_index("ix_job_run_logs_job_run", "job_run_logs", ["job_id", "run_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {idx["name"] for idx in inspector.get_indexes("job_run_logs")}
    if "ix_job_run_logs_job_run" in indexes:
        op.drop_index("ix_job_run_logs_job_run", table_name="job_run_logs")
    cols = {c["name"] for c in inspector.get_columns("job_run_logs")}
    if "run_id" in cols:
        op.drop_column("job_run_logs", "run_id")
