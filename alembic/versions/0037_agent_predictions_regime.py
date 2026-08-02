"""Add regime column to agent_predictions."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0037_agent_predictions_regime"
down_revision: Union[str, None] = "0036_agent_predictions_repair"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "agent_predictions" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("agent_predictions")}
    if "regime" not in cols:
        op.add_column("agent_predictions", sa.Column("regime", sa.String(8), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "agent_predictions" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("agent_predictions")}
    if "regime" in cols:
        op.drop_column("agent_predictions", "regime")
