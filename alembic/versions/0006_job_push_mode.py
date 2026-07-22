"""Add scheduled_jobs.push_mode for proactive session routing.

Revision ID: 0006_job_push_mode
Revises: 0005_research
Create Date: 2026-07-22
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_job_push_mode"
down_revision: Union[str, None] = "0005_research"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Builtin defaults by job id
_BUILTIN_PUSH: dict[str, str] = {
    "builtin_premarket_brief": "new_session",
    "builtin_close_review": "new_session",
    "builtin_weekly_evolution": "new_session",
    "builtin_intraday_alert": "job_session",
    "builtin_card_review": "job_session",
    "builtin_factor_eval": "job_session",
    "builtin_news_ingest": "timeline_only",
    "builtin_freshness_scan": "timeline_only",
    "builtin_macro_ingest": "timeline_only",
    "builtin_qlib_data_update": "timeline_only",
}


def upgrade() -> None:
    op.add_column(
        "scheduled_jobs",
        sa.Column(
            "push_mode",
            sa.String(32),
            nullable=False,
            server_default="job_session",
        ),
    )
    # Apply builtin-specific defaults; custom jobs keep job_session
    conn = op.get_bind()
    for jid, mode in _BUILTIN_PUSH.items():
        conn.execute(
            sa.text("UPDATE scheduled_jobs SET push_mode = :mode WHERE id = :id"),
            {"mode": mode, "id": jid},
        )


def downgrade() -> None:
    op.drop_column("scheduled_jobs", "push_mode")
