"""Add four-stage pipeline JSON to publish_runs.

Revision ID: 0044_publish_run_stages
Revises: 0043_publish_runs
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0044_publish_run_stages"
down_revision: Union[str, None] = "0043_publish_runs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "publish_runs" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("publish_runs")}
    if "stages" not in cols:
        op.add_column("publish_runs", sa.Column("stages", JSONB(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "publish_runs" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("publish_runs")}
    if "stages" in cols:
        op.drop_column("publish_runs", "stages")
