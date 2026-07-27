"""Allow null IC/ICIR on failed factor evaluations.

Revision ID: 0015_factor_eval_nullable_ic
Revises: 0014_capital_flows
Create Date: 2026-07-27
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015_factor_eval_nullable_ic"
down_revision: Union[str, None] = "0014_capital_flows"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "factor_evaluations",
        "ic",
        existing_type=sa.Float(),
        nullable=True,
        server_default=None,
    )
    op.alter_column(
        "factor_evaluations",
        "icir",
        existing_type=sa.Float(),
        nullable=True,
        server_default=None,
    )


def downgrade() -> None:
    op.execute("UPDATE factor_evaluations SET ic = 0 WHERE ic IS NULL")
    op.execute("UPDATE factor_evaluations SET icir = 0 WHERE icir IS NULL")
    op.alter_column(
        "factor_evaluations",
        "ic",
        existing_type=sa.Float(),
        nullable=False,
        server_default="0",
    )
    op.alter_column(
        "factor_evaluations",
        "icir",
        existing_type=sa.Float(),
        nullable=False,
        server_default="0",
    )
