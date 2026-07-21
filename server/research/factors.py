"""Factor library + evaluation (plan §7.2)."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation

STATUS_VALID = "valid"
STATUS_DECAYED = "decayed"
STATUS_UNEVALUATED = "unevaluated"


def _status_from_eval(ev: FactorEvaluation | None) -> str:
    if ev is None:
        return STATUS_UNEVALUATED
    # Decay heuristic: |IC| < 0.02 or ICIR < 0.3 → decayed; else valid
    if abs(float(ev.ic)) < 0.02 or float(ev.icir) < 0.3:
        return STATUS_DECAYED
    return STATUS_VALID


def factor_to_dict(row: Factor, *, latest: FactorEvaluation | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "formula": row.formula,
        "universe": row.universe,
        "frequency": row.frequency,
        "status": row.status,
        "meta": dict(row.meta or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "latest_ic": float(latest.ic) if latest else None,
        "latest_icir": float(latest.icir) if latest else None,
        "latest_evaluation_id": latest.id if latest else None,
        "status_label": {
            STATUS_VALID: "有效",
            STATUS_DECAYED: "衰减",
            STATUS_UNEVALUATED: "未评估",
        }.get(row.status, row.status),
    }


def eval_to_dict(row: FactorEvaluation) -> dict[str, Any]:
    return {
        "id": row.id,
        "factor_id": row.factor_id,
        "start_date": row.start_date,
        "end_date": row.end_date,
        "ic": float(row.ic),
        "icir": float(row.icir),
        "ic_win_rate": float(row.ic_win_rate),
        "layer_annual": list(row.layer_annual or []),
        "long_short_sharpe": float(row.long_short_sharpe),
        "turnover": float(row.turnover),
        "ic_series": list(row.ic_series or []),
        "meta": dict(row.meta or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def upsert_factor(
    *,
    name: str,
    category: str = "momentum",
    formula: str | None = None,
    universe: str = "CSI300",
    frequency: str = "daily",
    meta: dict[str, Any] | None = None,
    factor_id: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(Factor).where(Factor.name == name)
        existing = (await db.execute(q)).scalar_one_or_none()
        if existing:
            existing.category = category
            existing.formula = formula
            existing.universe = universe
            existing.frequency = frequency
            if meta:
                existing.meta = {**(existing.meta or {}), **meta}
            await db.commit()
            await db.refresh(existing)
            return factor_to_dict(existing)
        row = Factor(
            id=factor_id or uuid4().hex,
            name=name,
            category=category,
            formula=formula,
            universe=universe,
            frequency=frequency,
            status=STATUS_UNEVALUATED,
            meta=dict(meta or {}),
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return factor_to_dict(row)


async def import_evaluation(
    *,
    factor_id: str | None = None,
    factor_name: str | None = None,
    start_date: str,
    end_date: str,
    ic: float,
    icir: float,
    ic_win_rate: float = 0.0,
    layer_annual: list[Any] | None = None,
    long_short_sharpe: float = 0.0,
    turnover: float = 0.0,
    ic_series: list[Any] | None = None,
    meta: dict[str, Any] | None = None,
    evaluation_id: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        factor: Factor | None = None
        if factor_id:
            factor = await db.get(Factor, factor_id)
        elif factor_name:
            factor = (
                await db.execute(select(Factor).where(Factor.name == factor_name))
            ).scalar_one_or_none()
        if factor is None:
            raise ValueError("factor not found; create factor first or pass factor_name to upsert")

        layers = list(layer_annual or [])
        if not layers:
            # default 5-layer demo shape when caller omits
            layers = [round(-0.08 + i * 0.04, 4) for i in range(5)]

        series = list(ic_series or [])
        if not series:
            # synthetic monthly IC path around mean
            base = date.fromisoformat(end_date[:10]) if len(end_date) >= 10 else date.today()
            for i in range(12):
                d = (base - timedelta(days=30 * (11 - i))).isoformat()
                series.append({"date": d, "ic": round(ic + 0.02 * math.sin(i), 4)})

        ev = FactorEvaluation(
            id=evaluation_id or uuid4().hex,
            factor_id=factor.id,
            start_date=start_date,
            end_date=end_date,
            ic=float(ic),
            icir=float(icir),
            ic_win_rate=float(ic_win_rate),
            layer_annual=layers,
            long_short_sharpe=float(long_short_sharpe),
            turnover=float(turnover),
            ic_series=series,
            meta=dict(meta or {}),
        )
        db.add(ev)
        factor.status = _status_from_eval(ev)
        await db.commit()
        await db.refresh(ev)
        await db.refresh(factor)
        return {"factor": factor_to_dict(factor, latest=ev), "evaluation": eval_to_dict(ev)}


async def list_factors(*, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Factor).order_by(Factor.updated_at.desc()).offset(offset).limit(min(limit, 200))
            )
        ).scalars().all()
        items: list[dict[str, Any]] = []
        for f in rows:
            latest = (
                await db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == f.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            items.append(factor_to_dict(f, latest=latest))
        return {"items": items, "count": len(items)}


async def get_factor(factor_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Factor, factor_id)
        if row is None:
            return None
        evals = (
            await db.execute(
                select(FactorEvaluation)
                .where(FactorEvaluation.factor_id == factor_id)
                .order_by(FactorEvaluation.created_at.desc())
            )
        ).scalars().all()
        latest = evals[0] if evals else None
        d = factor_to_dict(row, latest=latest)
        d["evaluations"] = [eval_to_dict(e) for e in evals]
        return d


async def list_evaluation_ids() -> set[str]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(FactorEvaluation.id))).scalars().all()
        return set(rows)


def synthesize_evaluation_metrics(name: str) -> dict[str, Any]:
    """Deterministic offline metrics until qlib_bridge injects live factor data."""
    seed = sum(ord(c) for c in name) % 97
    ic = 0.02 + (seed % 20) * 0.002
    icir = 0.4 + (seed % 15) * 0.05
    win = 0.45 + (seed % 10) * 0.02
    layers = [round(-0.1 + i * 0.05 + (seed % 5) * 0.001, 4) for i in range(5)]
    sharpe = round(0.8 + (seed % 12) * 0.1, 3)
    turnover = round(0.15 + (seed % 8) * 0.02, 3)
    today = date.today()
    series = []
    for i in range(12):
        d = (today - timedelta(days=30 * (11 - i))).isoformat()
        series.append({"date": d, "ic": round(ic + 0.015 * math.sin(i + seed), 4)})
    return {
        "start_date": (today - timedelta(days=365)).isoformat(),
        "end_date": today.isoformat(),
        "ic": round(ic, 4),
        "icir": round(icir, 4),
        "ic_win_rate": round(win, 4),
        "layer_annual": layers,
        "long_short_sharpe": sharpe,
        "turnover": turnover,
        "ic_series": series,
    }


async def run_factor_eval_job() -> dict[str, Any]:
    """Job-driven evaluation: upsert demo factors + write evaluations."""
    defaults = [
        ("mom_20d", "momentum", "close / close.shift(20) - 1"),
        ("value_ep", "value", "1 / pe_ttm"),
        ("quality_roe", "quality", "roe_ttm"),
    ]
    written: list[str] = []
    for name, cat, formula in defaults:
        f = await upsert_factor(name=name, category=cat, formula=formula)
        metrics = synthesize_evaluation_metrics(name)
        result = await import_evaluation(
            factor_id=f["id"],
            meta={"source": "job_factor_eval", "asof": datetime.now(timezone.utc).isoformat()},
            **metrics,
        )
        written.append(result["evaluation"]["id"])
    return {"evaluations_written": len(written), "evaluation_ids": written}
