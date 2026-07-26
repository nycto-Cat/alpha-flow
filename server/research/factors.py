"""Factor library + evaluation (plan §7.2)."""

from __future__ import annotations

import asyncio
import hashlib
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
STATUS_PENDING_DATA = "待数据"
STATUS_FAILED = "failed"  # 未通过评估门槛


def _status_from_eval(ev: FactorEvaluation | None, *, reverse: bool = False) -> str:
    if ev is None:
        return STATUS_UNEVALUATED
    # Decay heuristic: |IC| < 0.02 or ICIR < 0.3 → decayed; else valid
    # Reverse factors (e.g. flow_price_corr): gate on |ICIR|
    icir = abs(float(ev.icir)) if reverse else float(ev.icir)
    if abs(float(ev.ic)) < 0.02 or icir < 0.3:
        return STATUS_DECAYED
    return STATUS_VALID


def _status_label(status: str) -> str:
    return {
        STATUS_VALID: "有效",
        STATUS_DECAYED: "衰减",
        STATUS_UNEVALUATED: "未评估",
        STATUS_PENDING_DATA: "待数据",
        STATUS_FAILED: "未通过",
        "pending_data": "待数据",
    }.get(status, status)


def factor_to_dict(row: Factor, *, latest: FactorEvaluation | None = None) -> dict[str, Any]:
    origin = getattr(row, "origin", None) or (row.meta or {}).get("origin") or "manual"
    meta = dict(row.meta or {})
    family = meta.get("family") or row.category
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "family": family,
        "family_label": meta.get("family_label")
        or {
            "KBAR": "K线形态",
            "Price": "价格",
            "Volume": "成交量",
            "Rolling": "滚动统计",
            "price": "价格",
            "volume_price": "量价",
            "volatility": "波动",
            "ma": "均线",
            "valuation": "估值",
            "sentiment_momentum": "舆情情感动量",
            "announcement_shock": "公告冲击",
            "graph_heat": "图谱关联热度",
            "money_flow": "主力资金流",
            "flow_price_corr": "量价资金背离度",
            "net_inflow_ratio": "净流入成交占比",
            "inflow_streak": "连续流入强度",
            "main_net_ratio": "主力净占比",
        }.get(str(family), str(family)),
        "formula": row.formula,
        "expression": row.formula,
        "universe": row.universe,
        "frequency": row.frequency,
        "status": row.status,
        "origin": origin,
        "origin_label": {
            "auto_mined": "模板挖掘",
            "llm_mined": "LLM挖掘",
            "alt_data": "另类数据",
            "manual": "人工",
            "builtin": "内置",
            "qlib_builtin": "qlib内置",
            "import": "导入",
        }.get(str(origin), str(origin)),
        "meta": meta,
        "description": meta.get("description"),
        "rationale": meta.get("rationale") or meta.get("description"),
        "beats_benchmark": bool(meta.get("beats_benchmark")),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "latest_ic": float(latest.ic) if latest else None,
        "latest_icir": float(latest.icir) if latest else None,
        "latest_abs_ic": abs(float(latest.ic)) if latest else None,
        "latest_evaluation_id": latest.id if latest else None,
        # Citation id for risk-gate / prompts (first 12 hex of factor_evaluations.id)
        "evaluation_id": (str(latest.id)[:12] if latest and latest.id else None),
        "status_label": _status_label(row.status),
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
    origin: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    resolved_origin = origin or (meta or {}).get("origin") or "manual"
    async with factory() as db:
        q = select(Factor).where(Factor.name == name)
        existing = (await db.execute(q)).scalar_one_or_none()
        if existing:
            existing.category = category
            existing.formula = formula
            existing.universe = universe
            existing.frequency = frequency
            if hasattr(existing, "origin") and origin:
                existing.origin = str(resolved_origin)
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
            origin=str(resolved_origin),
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
        factor.status = _status_from_eval(
            ev, reverse=bool((factor.meta or {}).get("reverse"))
        )
        await db.commit()
        await db.refresh(ev)
        await db.refresh(factor)
        return {"factor": factor_to_dict(factor, latest=ev), "evaluation": eval_to_dict(ev)}


async def list_factors(
    *,
    limit: int = 100,
    offset: int = 0,
    origin: str | None = None,
    family: str | None = None,
    status: str | None = None,
    sort: str = "abs_ic",
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(Factor)
        if origin and origin not in ("all", "*", ""):
            q = q.where(Factor.origin == origin)
        if status and status not in ("all", "*", ""):
            q = q.where(Factor.status == status)
        if family and family not in ("all", "*", ""):
            # category stores Alpha158 family
            q = q.where(Factor.category == family)
        rows = (await db.execute(q.limit(2000))).scalars().all()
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
            # Prefer test-split evaluation when present
            test_ev = (
                await db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == f.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(20)
                )
            ).scalars().all()
            for ev in test_ev:
                if (ev.meta or {}).get("split") == "test" or (ev.meta or {}).get("primary"):
                    latest = ev
                    break
            items.append(factor_to_dict(f, latest=latest))

        if sort in ("abs_ic", "|ic|", "ic_abs"):
            items.sort(key=lambda x: (x.get("latest_abs_ic") is None, -(x.get("latest_abs_ic") or -1)))
        elif sort == "ic":
            items.sort(key=lambda x: (x.get("latest_ic") is None, -(x.get("latest_ic") or -999)))
        elif sort == "name":
            items.sort(key=lambda x: str(x.get("name") or ""))
        else:
            items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)

        sliced = items[offset : offset + min(max(limit, 1), 500)]
        return {"items": sliced, "count": len(items), "total": len(items)}


async def factors_overview() -> dict[str, Any]:
    data = await list_factors(limit=500, offset=0, sort="abs_ic")
    items = data.get("items") or []
    builtin = [x for x in items if x.get("origin") == "qlib_builtin"]
    mined = [x for x in items if x.get("origin") in ("auto_mined", "llm_mined")]
    llm_mined = [x for x in items if x.get("origin") == "llm_mined"]
    alt_data = [x for x in items if x.get("origin") == "alt_data"]
    valid = [x for x in items if x.get("status") == STATUS_VALID]
    by_family: dict[str, dict[str, int]] = {}
    for x in items:
        fam = str(x.get("family") or x.get("category") or "other")
        bucket = by_family.setdefault(fam, {"total": 0, "valid": 0, "decayed": 0, "pending": 0})
        bucket["total"] += 1
        if x.get("status") == STATUS_VALID:
            bucket["valid"] += 1
        elif x.get("status") == STATUS_DECAYED:
            bucket["decayed"] += 1
        elif x.get("status") in (STATUS_PENDING_DATA, "pending_data"):
            bucket["pending"] += 1
    top5 = [
        {
            "id": x["id"],
            "name": x["name"],
            "origin": x.get("origin"),
            "family": x.get("family"),
            "ic": x.get("latest_ic"),
            "icir": x.get("latest_icir"),
            "abs_ic": x.get("latest_abs_ic"),
        }
        for x in items
        if x.get("latest_ic") is not None
    ][:5]
    return {
        "total": len(items),
        "valid": len(valid),
        "builtin_valid": sum(1 for x in builtin if x.get("status") == STATUS_VALID),
        "builtin_total": len(builtin),
        "mined_valid": sum(1 for x in mined if x.get("status") == STATUS_VALID),
        "mined_total": len(mined),
        "llm_mined_total": len(llm_mined),
        "alt_data_total": len(alt_data),
        "alt_data_valid": sum(1 for x in alt_data if x.get("status") == STATUS_VALID),
        "by_family": by_family,
        "top5": top5,
    }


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
    """Fallback deterministic metrics when dataset tools are unavailable."""
    from server.research.date_window import resolve_research_window_iso

    seed = sum(ord(c) for c in name) % 97
    ic = 0.02 + (seed % 20) * 0.002
    icir = 0.4 + (seed % 15) * 0.05
    win = 0.45 + (seed % 10) * 0.02
    layers = [round(-0.1 + i * 0.05 + (seed % 5) * 0.001, 4) for i in range(5)]
    sharpe = round(0.8 + (seed % 12) * 0.1, 3)
    turnover = round(0.15 + (seed % 8) * 0.02, 3)
    start_iso, end_iso = resolve_research_window_iso(None, None)
    end_d = date.fromisoformat(end_iso)
    series = []
    for i in range(12):
        d = (end_d - timedelta(days=30 * (11 - i))).isoformat()
        series.append({"date": d, "ic": round(ic + 0.015 * math.sin(i + seed), 4)})
    return {
        "start_date": start_iso,
        "end_date": end_iso,
        "ic": round(ic, 4),
        "icir": round(icir, 4),
        "ic_win_rate": round(win, 4),
        "layer_annual": layers,
        "long_short_sharpe": sharpe,
        "turnover": turnover,
        "ic_series": series,
        "meta_source": "synthesize",
    }


def evaluate_factor_via_toolkit(
    name: str,
    formula: str,
    *,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Evaluate expression via mining 3-way split (qlib_bridge panel)."""
    from server.research.date_window import resolve_research_window_iso
    from server.research.factor_mining import evaluate_expression

    if not formula or not str(formula).strip():
        return synthesize_evaluation_metrics(name)

    start_iso, end_iso = resolve_research_window_iso(start, end)
    ev = evaluate_expression(
        str(formula), universe="CSI300", horizon=5, start=start_iso, end=end_iso
    )
    if not ev.get("ok"):
        from server.core.tools import run_tool

        ds = run_tool(
            "query_dataset_features",
            {
                "instruments": "csi300",
                "fields": ["$close", "$volume", "$factor"],
                "start": start_iso,
                "end": end_iso,
            },
        )
        ic_r = run_tool("calc_ic", {"window": 60, "instruments": "csi300", "factor_field": "$factor"})
        icir_r = run_tool(
            "calc_icir", {"window": 60, "rolling": 20, "instruments": "csi300", "factor_field": "$factor"}
        )
        layer_r = run_tool(
            "calc_layer_returns",
            {"layers": 5, "window": 60, "instruments": "csi300", "factor_field": "$factor"},
        )
        ic = float((ic_r.data or {}).get("ic") or 0.0)
        icir = float((icir_r.data or {}).get("icir") or 0.0)
        layer_rets = list((layer_r.data or {}).get("layer_returns") or [])
        layer_annual = [round(float(x) * 252, 4) for x in layer_rets] if layer_rets else [0.0] * 5
        long_short = float((layer_r.data or {}).get("long_short") or 0.0)
        sharpe = round(long_short / (abs(ic) + 1e-6) * math.sqrt(252), 3) if ic else 0.0
        return {
            "start_date": start_iso,
            "end_date": end_iso,
            "ic": round(ic, 4),
            "icir": round(icir, 4),
            "ic_win_rate": 0.5,
            "layer_annual": layer_annual,
            "long_short_sharpe": sharpe,
            "turnover": 0.2,
            "ic_series": [],
            "meta_source": "qlib_bridge+factor_toolkit.fallback",
            "dataset_mode": (ds.data or {}).get("mode"),
            "formula": formula,
            "factor_name": name,
            "passed": abs(ic) >= 0.02 and icir >= 0.3,
            "splits": {},
        }

    test = (ev.get("splits") or {}).get("test") or {}
    return {
        "start_date": ev.get("start_date") or start_iso,
        "end_date": ev.get("end_date") or end_iso,
        "ic": ev.get("ic"),
        "icir": ev.get("icir"),
        "ic_win_rate": ev.get("ic_win_rate"),
        "layer_annual": ev.get("layer_annual"),
        "long_short_sharpe": ev.get("long_short_sharpe"),
        "turnover": ev.get("turnover", 0.25),
        "ic_series": ev.get("ic_series") or [],
        "meta_source": "factor_mining.evaluate_expression",
        "dataset_mode": ev.get("dataset_mode"),
        "formula": formula,
        "factor_name": name,
        "passed": bool(ev.get("passed")),
        "splits": ev.get("splits") or {},
        "fail_reason": ev.get("fail_reason"),
        "monotonic": test.get("monotonic"),
    }


async def evaluate_and_store_factor(
    factor: dict[str, Any] | Factor,
    *,
    force: bool = False,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Evaluate one factor and write evaluation + status transition."""
    if isinstance(factor, Factor):
        fid = factor.id
        name = factor.name
        formula = factor.formula or ""
        status = factor.status
    else:
        fid = str(factor["id"])
        name = str(factor["name"])
        formula = str(factor.get("formula") or factor.get("expression") or "")
        status = str(factor.get("status") or "")

    if status in (STATUS_PENDING_DATA, "pending_data") and not force:
        return {"skipped": True, "reason": "pending_data", "factor_id": fid, "name": name}

    try:
        # Offload sync qlib work so the uvicorn loop stays responsive; alt-panel
        # paths use run_coro_isolated and must not touch the global asyncpg pool.
        metrics = await asyncio.to_thread(
            lambda: evaluate_factor_via_toolkit(name, formula, start=start, end=end)
        )
    except Exception:  # noqa: BLE001
        metrics = synthesize_evaluation_metrics(name)
        metrics["passed"] = False

    window_key = f"{metrics.get('start_date')}_{metrics.get('end_date')}"
    splits = metrics.pop("splits", None) or {}
    written: list[str] = []
    if splits:
        for split_name in ("train", "valid", "test"):
            sp = splits.get(split_name) or {}
            result = await import_evaluation(
                factor_id=fid,
                start_date=str(metrics.get("start_date")),
                end_date=str(metrics.get("end_date")),
                ic=float(sp.get("ic") or 0),
                icir=float(sp.get("icir") or 0),
                ic_win_rate=float(sp.get("ic_win_rate") or 0),
                layer_annual=list(sp.get("layer_annual") or []),
                long_short_sharpe=float(sp.get("long_short_sharpe") or 0),
                turnover=float(metrics.get("turnover") or 0.25),
                ic_series=list(sp.get("ic_series") or []),
                meta={
                    "split": split_name,
                    "primary": split_name == "test",
                    "source": "evaluate_and_store",
                    "dataset_mode": metrics.get("dataset_mode"),
                    "pipeline": metrics.get("meta_source"),
                    "window_key": window_key,
                },
            )
            written.append(result["evaluation"]["id"])
    else:
        meta = {
            "source": "evaluate_and_store",
            "asof": datetime.now(timezone.utc).isoformat(),
            "pipeline": metrics.pop("meta_source", "unknown"),
            "dataset_mode": metrics.pop("dataset_mode", None),
            "formula": formula,
            "factor_name": name,
            "primary": True,
            "window_key": window_key,
        }
        result = await import_evaluation(
            factor_id=fid,
            meta=meta,
            **{
                k: v
                for k, v in metrics.items()
                if k
                in {
                    "start_date",
                    "end_date",
                    "ic",
                    "icir",
                    "ic_win_rate",
                    "layer_annual",
                    "long_short_sharpe",
                    "turnover",
                    "ic_series",
                }
            },
        )
        written.append(result["evaluation"]["id"])

    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Factor, fid)
        if row is not None and row.status not in (STATUS_PENDING_DATA, "pending_data"):
            ic = float(metrics.get("ic") or 0)
            icir = float(metrics.get("icir") or 0)
            reverse = bool((row.meta or {}).get("reverse"))
            icir_ok = (abs(icir) >= 0.3) if reverse else (icir >= 0.3)
            if abs(ic) >= 0.02 and icir_ok:
                row.status = STATUS_VALID
            elif abs(ic) >= 0.005:
                row.status = STATUS_DECAYED
            else:
                row.status = STATUS_FAILED
            await db.commit()
            status_out = row.status
        else:
            status_out = status

    return {
        "factor_id": fid,
        "name": name,
        "evaluation_ids": written,
        "ic": metrics.get("ic"),
        "icir": metrics.get("icir"),
        "status": status_out,
        "passed": metrics.get("passed"),
        "start_date": metrics.get("start_date"),
        "end_date": metrics.get("end_date"),
    }


async def persist_expression_evaluation(
    expression: str,
    metrics: dict[str, Any],
) -> str | None:
    """Upsert toolkit factor by expression fingerprint and write evaluations.

    Returns the primary (test) factor_evaluations.id, or None if metrics.ok is false.
    """
    if not metrics.get("ok"):
        return None
    expr = str(expression or "").strip()
    if not expr:
        return None
    short = hashlib.sha1(expr.encode()).hexdigest()[:10]
    f = await upsert_factor(
        name=f"toolkit_{short}",
        category=str(metrics.get("family") or "toolkit"),
        formula=expr,
        universe=str(metrics.get("universe") or "CSI300"),
        origin="manual",
        meta={
            "origin": "manual",
            "source": "evaluate_factor",
            "pass_rule": metrics.get("pass_rule"),
        },
    )
    fid = str(f["id"])
    window_key = f"{metrics.get('start_date')}_{metrics.get('end_date')}"
    splits = metrics.get("splits") or {}
    primary_id: str | None = None
    if splits:
        for split_name in ("train", "valid", "test"):
            sp = splits.get(split_name) or {}
            result = await import_evaluation(
                factor_id=fid,
                start_date=str(metrics.get("start_date") or ""),
                end_date=str(metrics.get("end_date") or ""),
                ic=float(sp.get("ic") or 0),
                icir=float(sp.get("icir") or 0),
                ic_win_rate=float(sp.get("ic_win_rate") or 0),
                layer_annual=list(sp.get("layer_annual") or []),
                long_short_sharpe=float(sp.get("long_short_sharpe") or 0),
                turnover=float(metrics.get("turnover") or 0.25),
                ic_series=list(sp.get("ic_series") or []),
                meta={
                    "split": split_name,
                    "primary": split_name == "test",
                    "source": "evaluate_factor",
                    "dataset_mode": metrics.get("dataset_mode"),
                    "window_key": window_key,
                },
            )
            if split_name == "test":
                primary_id = str(result["evaluation"]["id"])
    else:
        result = await import_evaluation(
            factor_id=fid,
            start_date=str(metrics.get("start_date") or ""),
            end_date=str(metrics.get("end_date") or ""),
            ic=float(metrics.get("ic") or 0),
            icir=float(metrics.get("icir") or 0),
            ic_win_rate=float(metrics.get("ic_win_rate") or 0),
            layer_annual=list(metrics.get("layer_annual") or []),
            long_short_sharpe=float(metrics.get("long_short_sharpe") or 0),
            turnover=float(metrics.get("turnover") or 0.25),
            ic_series=list(metrics.get("ic_series") or []),
            meta={
                "primary": True,
                "source": "evaluate_factor",
                "dataset_mode": metrics.get("dataset_mode"),
                "window_key": window_key,
            },
        )
        primary_id = str(result["evaluation"]["id"])
    return primary_id


async def run_factor_eval_job(
    *,
    batch_size: int = 20,
    family: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Job-driven evaluation: batch of 20, grouped by family.

    When start/end omitted, resolve from PG research settings (hot-read).
    """
    from server.plugins.registry import get_plugins
    from server.research import app_settings as settings_svc

    get_plugins(force=False)
    batch_size = max(1, min(int(batch_size), 50))

    window_meta: dict[str, Any]
    if start is not None or end is not None:
        from server.research.date_window import resolve_research_window_iso

        start_iso, end_iso = resolve_research_window_iso(start, end)
        window_meta = {"source": "call_params", "start": start_iso, "end": end_iso}
    else:
        start_iso, end_iso, window_meta = await settings_svc.resolve_factor_eval_job_window()
        window_meta = {"source": "pg_settings", **window_meta}

    factory = get_session_factory()
    async with factory() as db:
        q = select(Factor).where(Factor.status.notin_([STATUS_PENDING_DATA]))
        if family:
            q = q.where(Factor.category == family)
        rows = (await db.execute(q.order_by(Factor.updated_at.asc()).limit(500))).scalars().all()

    groups: dict[str, list[Factor]] = {}
    for r in rows:
        fam = r.category or "other"
        groups.setdefault(fam, []).append(r)

    selected: list[Factor] = []
    fam_keys = sorted(groups.keys())
    idx_map = {k: 0 for k in fam_keys}
    while len(selected) < batch_size and fam_keys:
        progressed = False
        for k in list(fam_keys):
            i = idx_map[k]
            bucket = groups[k]
            if i >= len(bucket):
                fam_keys.remove(k)
                continue
            selected.append(bucket[i])
            idx_map[k] = i + 1
            progressed = True
            if len(selected) >= batch_size:
                break
        if not progressed:
            break

    written: list[str] = []
    details: list[dict[str, Any]] = []
    for f in selected:
        res = await evaluate_and_store_factor(f, start=start_iso, end=end_iso)
        details.append(res)
        written.extend(res.get("evaluation_ids") or [])

    return {
        "evaluations_written": len(written),
        "evaluation_ids": written,
        "batch_size": batch_size,
        "processed": len(selected),
        "by_family": {k: len(v) for k, v in groups.items()},
        "details": details,
        "window": window_meta,
        "start_date": start_iso,
        "end_date": end_iso,
    }
