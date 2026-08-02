"""Factor vector cache for in-memory dedup (mining job)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from server.research.factor_mining import DUP_CORR, _factor_vector, _pearson
from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorVectorCache

logger = logging.getLogger(__name__)

LIBRARY_VECTOR_LIMIT = 40


async def load_library_canonical_hashes() -> set[str]:
    from server.research.expr_canonical import canonical_hash_short

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(Factor.formula).where(Factor.formula.is_not(None)))
        ).scalars().all()
    return {canonical_hash_short(str(f)) for f in rows if f}


async def load_valid_library_factors(*, limit: int = LIBRARY_VECTOR_LIMIT) -> list[Factor]:
    factory = get_session_factory()
    async with factory() as db:
        return list(
            (
                await db.execute(
                    select(Factor)
                    .where(Factor.status == "valid", Factor.formula.is_not(None))
                    .limit(max(1, limit))
                )
            ).scalars().all()
        )


async def load_cached_vectors(
    factor_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """factor_id → {vector, vector_date, name}."""
    if not factor_ids:
        return {}
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(FactorVectorCache, Factor.name)
                .join(Factor, Factor.id == FactorVectorCache.factor_id)
                .where(FactorVectorCache.factor_id.in_(factor_ids))
            )
        ).all()
    out: dict[str, dict[str, Any]] = {}
    for cache, name in rows:
        out[cache.factor_id] = {
            "vector": list(cache.vec_json or []),
            "vector_date": cache.vector_date,
            "name": name,
        }
    return out


async def upsert_vector_cache(
    *,
    factor_id: str,
    vector: list[float],
    vector_date: str,
) -> None:
    factory = get_session_factory()
    now = datetime.now(timezone.utc)
    async with factory() as db:
        row = await db.get(FactorVectorCache, factor_id)
        if row is None:
            row = FactorVectorCache(
                factor_id=factor_id,
                vector_date=vector_date,
                vec_json=list(vector),
                updated_at=now,
            )
            db.add(row)
        else:
            row.vector_date = vector_date
            row.vec_json = list(vector)
            row.updated_at = now
        await db.commit()


async def refresh_vectors_from_panels(
    factor_panels: dict[str, list[dict[str, Any]]],
    *,
    vector_date: str,
) -> int:
    """Upsert cache rows from factor_id → panel map."""
    n = 0
    for fid, panel in factor_panels.items():
        vec = _factor_vector(panel)
        if len(vec) < 10:
            continue
        await upsert_vector_cache(factor_id=fid, vector=vec, vector_date=vector_date)
        n += 1
    return n


def correlation_from_vectors(
    cand_vec: list[float],
    library_vectors: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Memory pearson dedup vs cached library vectors."""
    if len(cand_vec) < 30:
        return {"duplicate": False, "max_corr": 0.0, "against": None, "note": "vector too short"}

    best = 0.0
    against: dict[str, Any] | None = None
    for fid, meta in library_vectors.items():
        vec = meta.get("vector") or []
        n = min(len(cand_vec), len(vec))
        if n < 30:
            continue
        corr = abs(_pearson(cand_vec[-n:], vec[-n:]))
        if corr > best:
            best = corr
            against = {
                "id": fid,
                "name": meta.get("name"),
                "corr": round(corr, 4),
            }
    return {
        "duplicate": bool(against and against["corr"] >= DUP_CORR),
        "max_corr": round(best, 4),
        "against": against,
    }
