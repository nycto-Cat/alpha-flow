"""Backfill factors.meta.provenance (classic / mined_llm / manual).

Revision ID: 0040_factor_provenance
Revises: 0039_replay_agent_decisions
"""

from __future__ import annotations

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0040_factor_provenance"
down_revision: Union[str, None] = "0039_replay_agent_decisions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from server.research.factor_provenance import classify_provenance

    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, name, origin, formula, meta FROM factors")
    ).mappings().all()
    for row in rows:
        meta = dict(row["meta"] or {})
        if meta.get("provenance") in ("classic", "mined_llm", "manual"):
            continue
        prov = classify_provenance(
            origin=row.get("origin"),
            meta=meta,
            formula=row.get("formula"),
            name=row.get("name"),
        )
        meta["provenance"] = prov
        bind.execute(
            sa.text("UPDATE factors SET meta = CAST(:meta AS jsonb) WHERE id = :id"),
            {"id": row["id"], "meta": json.dumps(meta)},
        )


def downgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, meta FROM factors")).mappings().all()
    for row in rows:
        meta = dict(row["meta"] or {})
        if "provenance" not in meta:
            continue
        meta.pop("provenance", None)
        bind.execute(
            sa.text("UPDATE factors SET meta = CAST(:meta AS jsonb) WHERE id = :id"),
            {"id": row["id"], "meta": json.dumps(meta)},
        )
