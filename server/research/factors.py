"""Factor library + evaluation (plan §7.2)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from server.storage.db import get_session_factory
from server.storage.models import CapitalFlow, Factor, FactorEvaluation, StockDaily

logger = logging.getLogger(__name__)

STATUS_VALID = "valid"
STATUS_DECAYED = "decayed"
STATUS_UNEVALUATED = "unevaluated"
STATUS_PENDING_DATA = "待数据"
STATUS_FAILED = "failed"  # 未通过评估门槛（IC/ICIR gate）

# factor_evaluations.meta["status"] for hard eval failures (expr/data/qlib)
EVAL_META_FAILED = "failed"

# Families whose eval depends on capital_flows / money_flow / price-volume tables
_CF_FAMILIES = frozenset(
    {"flow_price_corr", "net_inflow_ratio", "inflow_streak", "main_net_ratio"}
)
_MONEY_FLOW_FAMILIES = frozenset({"money_flow"})
_PRICE_VOLUME_FAMILIES = frozenset(
    {
        "KBAR",
        "Price",
        "Volume",
        "Rolling",
        "price",
        "volume_price",
        "volatility",
        "ma",
        "valuation",
        "momentum",
    }
)

_BATCH_SIZE_DEFAULT = 50
_BATCH_SIZE_CAP = 50


def is_reverse_factor(meta: dict[str, Any] | None, *, category: str | None = None) -> bool:
    m = meta or {}
    if m.get("reverse"):
        return True
    fam = str(m.get("family") or category or "")
    return fam in _CF_FAMILIES


def eval_passes_gate(ev: FactorEvaluation | None, *, reverse: bool = False) -> bool:
    """|IC|≥0.02 and ICIR≥0.3 (reverse families: |ICIR|)."""
    return _status_from_eval(ev, reverse=reverse) == STATUS_VALID


def eval_passes_gate_metrics(
    *,
    ic: float | None,
    icir: float | None,
    meta: dict[str, Any] | None = None,
    reverse: bool = False,
) -> bool:
    if (meta or {}).get("status") == EVAL_META_FAILED:
        return False
    if ic is None or icir is None:
        return False
    icir_val = abs(float(icir)) if reverse else float(icir)
    return abs(float(ic)) >= 0.02 and icir_val >= 0.3


def _status_from_eval(ev: FactorEvaluation | None, *, reverse: bool = False) -> str:
    if ev is None:
        return STATUS_UNEVALUATED
    if (ev.meta or {}).get("status") == EVAL_META_FAILED:
        return STATUS_UNEVALUATED
    if ev.ic is None or ev.icir is None:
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
        "eval_failed": "评估失败",
    }.get(status, status)


def _display_coverage(
    row: Factor, latest: FactorEvaluation | None
) -> tuple[str, str, str | None]:
    """Return (coverage_key, label, detail) for UI triad + library status."""
    meta = dict(row.meta or {})
    if row.status in (STATUS_PENDING_DATA, "pending_data"):
        reason = (
            meta.get("pending_reason")
            or (
                f"缺 {', '.join(meta['pending_fields'])}"
                if meta.get("pending_fields")
                else None
            )
            or "依赖数据未就绪"
        )
        return "pending_data", "待数据", str(reason)
    if latest is not None and (latest.meta or {}).get("status") == EVAL_META_FAILED:
        err = (latest.meta or {}).get("error") or "评估失败"
        return "eval_failed", "评估失败", str(err)
    if latest is None:
        return "unevaluated", "未评估", None
    return "done", _status_label(row.status), None


def _origin_filter_values(origin: str | None) -> list[str] | None:
    """Parse origin query: single value or comma-separated multi-value. None = no filter."""
    if not origin or origin in ("all", "*", ""):
        return None
    vals = [v.strip() for v in str(origin).split(",") if v.strip()]
    return vals or None


def _factor_display_name(*, name: str, origin: str, formula: str | None) -> str:
    """Alt factors show normalized Alt.Op(N); others keep stored name."""
    if str(origin) == "alt_data" and formula:
        from server.research.alt_factors import parse_alt_expression

        parsed = parse_alt_expression(str(formula))
        if parsed and parsed.get("expression"):
            return str(parsed["expression"])
    return name


def factor_to_dict(row: Factor, *, latest: FactorEvaluation | None = None) -> dict[str, Any]:
    from server.research.factor_provenance import PROVENANCE_LABELS, classify_provenance

    origin = getattr(row, "origin", None) or (row.meta or {}).get("origin") or "manual"
    meta = dict(row.meta or {})
    provenance = classify_provenance(
        origin=str(origin),
        meta=meta,
        formula=row.formula,
        name=row.name,
    )
    family = meta.get("family") or row.category
    cov, cov_label, cov_detail = _display_coverage(row, latest)
    status_label = (
        cov_label
        if cov in ("unevaluated", "pending_data", "eval_failed")
        else _status_label(row.status)
    )
    name = row.name
    display_name = _factor_display_name(name=name, origin=str(origin), formula=row.formula)
    return {
        "id": row.id,
        "name": name,
        "display_name": display_name,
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
        "provenance": provenance,
        "provenance_label": PROVENANCE_LABELS.get(provenance, provenance),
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
        "latest_ic": float(latest.ic) if latest and latest.ic is not None else None,
        "latest_icir": float(latest.icir) if latest and latest.icir is not None else None,
        "latest_abs_ic": abs(float(latest.ic)) if latest and latest.ic is not None else None,
        "latest_evaluation_id": latest.id if latest else None,
        # Citation id for risk-gate / prompts (first 12 hex of factor_evaluations.id)
        "evaluation_id": (str(latest.id)[:12] if latest and latest.id else None),
        "status_label": status_label,
        "eval_coverage": cov,
        "display_status_label": cov_label,
        "eval_detail": cov_detail,
    }


def eval_to_dict(row: FactorEvaluation) -> dict[str, Any]:
    return {
        "id": row.id,
        "factor_id": row.factor_id,
        "start_date": row.start_date,
        "end_date": row.end_date,
        "ic": float(row.ic) if row.ic is not None else None,
        "icir": float(row.icir) if row.icir is not None else None,
        "ic_win_rate": float(row.ic_win_rate),
        "layer_annual": list(row.layer_annual or []),
        "long_short_sharpe": float(row.long_short_sharpe),
        "turnover": float(row.turnover),
        "ic_series": list(row.ic_series or []),
        "meta": dict(row.meta or {}),
        "eval_status": (row.meta or {}).get("status"),
        "eval_error": (row.meta or {}).get("error"),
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
    status: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    from server.research.factor_provenance import classify_provenance, provenance_for_origin

    resolved_origin = origin or (meta or {}).get("origin") or "manual"
    merged_meta = dict(meta or {})
    if "provenance" not in merged_meta:
        merged_meta["provenance"] = provenance_for_origin(str(resolved_origin))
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
                patch = dict(meta)
                if "provenance" not in patch:
                    patch["provenance"] = classify_provenance(
                        origin=str(getattr(existing, "origin", None) or resolved_origin),
                        meta={**(existing.meta or {}), **patch},
                        formula=formula or existing.formula,
                        name=name,
                    )
                existing.meta = {**(existing.meta or {}), **patch}
            # Seed/upsert must not demote unevaluated→待数据; promote is job's job
            if (
                status == STATUS_UNEVALUATED
                and existing.status in (STATUS_PENDING_DATA, "pending_data")
            ):
                existing.status = STATUS_UNEVALUATED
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
            status=status or STATUS_UNEVALUATED,
            origin=str(resolved_origin),
            meta={
                **merged_meta,
                "provenance": classify_provenance(
                    origin=str(resolved_origin),
                    meta=merged_meta,
                    formula=formula,
                    name=name,
                ),
            },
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
    ic: float | None = 0.0,
    icir: float | None = 0.0,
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

        meta_out = dict(meta or {})
        is_failed = meta_out.get("status") == EVAL_META_FAILED

        layers = list(layer_annual or [])
        if not layers and not is_failed:
            # default 5-layer demo shape when caller omits
            layers = [round(-0.08 + i * 0.04, 4) for i in range(5)]

        series = list(ic_series or [])
        if not series and not is_failed:
            # synthetic monthly IC path around mean
            base = date.fromisoformat(end_date[:10]) if len(end_date) >= 10 else date.today()
            ic_base = float(ic or 0.0)
            for i in range(12):
                d = (base - timedelta(days=30 * (11 - i))).isoformat()
                series.append({"date": d, "ic": round(ic_base + 0.02 * math.sin(i), 4)})

        ev = FactorEvaluation(
            id=evaluation_id or uuid4().hex,
            factor_id=factor.id,
            start_date=start_date,
            end_date=end_date,
            ic=None if is_failed else (None if ic is None else float(ic)),
            icir=None if is_failed else (None if icir is None else float(icir)),
            ic_win_rate=float(ic_win_rate),
            layer_annual=layers,
            long_short_sharpe=float(long_short_sharpe),
            turnover=float(turnover),
            ic_series=series,
            meta=meta_out,
        )
        db.add(ev)
        if not is_failed:
            factor.status = _status_from_eval(
                ev, reverse=bool((factor.meta or {}).get("reverse"))
            )
        # Failed runs: leave Factor.status unchanged; UI uses eval_coverage=eval_failed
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
        origin_vals = _origin_filter_values(origin)
        if origin_vals:
            q = q.where(Factor.origin.in_(origin_vals))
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

    evaluated = sum(1 for x in items if x.get("eval_coverage") == "done")
    pending_data = sum(1 for x in items if x.get("eval_coverage") == "pending_data")
    eval_failed = sum(1 for x in items if x.get("eval_coverage") == "eval_failed")
    never_eval = sum(1 for x in items if x.get("eval_coverage") == "unevaluated")
    backlog = never_eval + eval_failed
    eta_days = int(math.ceil(backlog / float(_BATCH_SIZE_DEFAULT))) if backlog else 0
    coverage = {
        "total": len(items),
        "evaluated": evaluated,
        "pending_data": pending_data,
        "failed": eval_failed,
        "unevaluated": never_eval,
        "batch_size": _BATCH_SIZE_DEFAULT,
        "eta_trading_days": eta_days,
    }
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
        "coverage": coverage,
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
    """Evaluate expression via mining 3-way split (qlib_bridge panel).

    Raises ValueError on empty/invalid expression or hard eval failure so callers
    can persist an explicit failed evaluation record.
    """
    from server.research.date_window import resolve_research_window_iso
    from server.research.factor_mining import evaluate_expression

    if not formula or not str(formula).strip():
        raise ValueError("empty formula")

    start_iso, end_iso = resolve_research_window_iso(start, end)
    ev = evaluate_expression(
        str(formula), universe="CSI300", horizon=5, start=start_iso, end=end_iso
    )
    if not ev.get("ok"):
        err = ev.get("error") or ev.get("fail_reason") or "expression evaluation failed"
        raise ValueError(str(err))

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


async def _store_failed_evaluation(
    *,
    factor_id: str,
    name: str,
    formula: str,
    error: str,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Persist a visible failed evaluation (ic=null, meta.status=failed)."""
    from server.research.date_window import resolve_research_window_iso

    start_iso, end_iso = resolve_research_window_iso(start, end)
    result = await import_evaluation(
        factor_id=factor_id,
        start_date=start_iso,
        end_date=end_iso,
        ic=None,
        icir=None,
        ic_win_rate=0.0,
        layer_annual=[],
        long_short_sharpe=0.0,
        turnover=0.0,
        ic_series=[],
        meta={
            "status": EVAL_META_FAILED,
            "error": str(error)[:2000],
            "source": "evaluate_and_store",
            "primary": True,
            "formula": formula,
            "factor_name": name,
            "asof": datetime.now(timezone.utc).isoformat(),
            "window_key": f"{start_iso}_{end_iso}",
        },
    )
    return {
        "factor_id": factor_id,
        "name": name,
        "evaluation_ids": [result["evaluation"]["id"]],
        "ic": None,
        "icir": None,
        "status": STATUS_UNEVALUATED,
        "passed": False,
        "failed": True,
        "error": str(error),
        "start_date": start_iso,
        "end_date": end_iso,
        "factor": result.get("factor"),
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
    except Exception as exc:  # noqa: BLE001
        logger.warning("factor eval failed name=%s err=%s", name, exc)
        return await _store_failed_evaluation(
            factor_id=fid,
            name=name,
            formula=formula,
            error=str(exc),
            start=start,
            end=end,
        )

    window_key = f"{metrics.get('start_date')}_{metrics.get('end_date')}"
    splits = metrics.pop("splits", None) or {}
    written: list[str] = []
    if splits:
        for split_name in ("train", "valid", "test"):
            sp = splits.get(split_name) or {}
            ic_raw = sp.get("ic")
            icir_raw = sp.get("icir")
            if ic_raw is None or icir_raw is None:
                logger.warning(
                    "跳过：因子 %s 指标缺失（split=%s ic=%s icir=%s）",
                    fid,
                    split_name,
                    ic_raw,
                    icir_raw,
                )
                continue
            result = await import_evaluation(
                factor_id=fid,
                start_date=str(metrics.get("start_date")),
                end_date=str(metrics.get("end_date")),
                ic=float(ic_raw),
                icir=float(icir_raw) if icir_raw is not None else None,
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
                    **dict(sp.get("icir_guard") or {}),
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
            ic_raw = metrics.get("ic")
            icir_raw = metrics.get("icir")
            if ic_raw is None or icir_raw is None:
                logger.warning("跳过：因子 %s 状态更新指标缺失（ic/icir）", fid)
                status_out = status
            else:
                ic = float(ic_raw)
                icir = float(icir_raw)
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
            ic_raw = sp.get("ic")
            icir_raw = sp.get("icir")
            if ic_raw is None or icir_raw is None:
                logger.warning(
                    "跳过：因子 %s 指标缺失（split=%s ic=%s icir=%s）",
                    fid,
                    split_name,
                    ic_raw,
                    icir_raw,
                )
                continue
            result = await import_evaluation(
                factor_id=fid,
                start_date=str(metrics.get("start_date") or ""),
                end_date=str(metrics.get("end_date") or ""),
                ic=float(ic_raw),
                icir=float(icir_raw),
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
        ic_raw = metrics.get("ic")
        icir_raw = metrics.get("icir")
        if ic_raw is None or icir_raw is None:
            raise ValueError("evaluate_factor metrics missing ic/icir")
        result = await import_evaluation(
            factor_id=fid,
            start_date=str(metrics.get("start_date") or ""),
            end_date=str(metrics.get("end_date") or ""),
            ic=float(ic_raw),
            icir=float(icir_raw),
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


async def _family_of(row: Factor) -> str:
    return str((row.meta or {}).get("family") or row.category or "other")


def _pending_reason_for_family(family: str) -> str:
    if family in _CF_FAMILIES:
        return "缺 capital_flows 数据"
    if family in _MONEY_FLOW_FAMILIES:
        return "money_flow 源接口不可达"
    if family in _PRICE_VOLUME_FAMILIES:
        return "缺 stock_daily 覆盖"
    return "依赖数据未就绪"


async def _probe_capital_flows_ok(db) -> bool:
    cutoff = date.today() - timedelta(days=5)
    n = (
        await db.execute(
            select(func.count())
            .select_from(CapitalFlow)
            .where(CapitalFlow.trade_date >= cutoff)
        )
    ).scalar_one()
    return int(n or 0) > 0


async def _probe_stock_daily_ok(db) -> bool:
    cutoff = date.today() - timedelta(days=5)
    n = (
        await db.execute(
            select(func.count()).select_from(StockDaily).where(StockDaily.trade_date >= cutoff)
        )
    ).scalar_one()
    return int(n or 0) > 0


def _probe_money_flow_ok() -> bool:
    try:
        from server.market.money_flow import fetch_money_flow

        rows, _src = fetch_money_flow("000001", days=5)
        return bool(rows)
    except Exception as exc:  # noqa: BLE001
        logger.info("money_flow probe failed: %s", exc)
        return False


async def probe_family_data_ready(family: str, db) -> tuple[bool, str]:
    """Return (ready, reason_if_not) for a factor family's data dependency."""
    reason = _pending_reason_for_family(family)
    if family in _CF_FAMILIES:
        ok = await _probe_capital_flows_ok(db)
        return ok, reason
    if family in _MONEY_FLOW_FAMILIES:
        ok = await asyncio.to_thread(_probe_money_flow_ok)
        return ok, reason
    if family in _PRICE_VOLUME_FAMILIES:
        ok = await _probe_stock_daily_ok(db)
        return ok, reason
    # Unknown pending family: keep waiting with generic reason
    return False, reason


async def promote_pending_data_factors(*, family: str | None = None) -> dict[str, Any]:
    """Probe 待数据 factors and promote those whose data deps are satisfied."""
    factory = get_session_factory()
    promoted_ids: list[str] = []
    remaining_by_family: dict[str, dict[str, Any]] = {}
    probe_cache: dict[str, tuple[bool, str]] = {}

    async with factory() as db:
        q = select(Factor).where(Factor.status.in_([STATUS_PENDING_DATA, "pending_data"]))
        if family:
            q = q.where(Factor.category == family)
        rows = (await db.execute(q)).scalars().all()
        for row in rows:
            fam = _family_of(row)
            if fam not in probe_cache:
                probe_cache[fam] = await probe_family_data_ready(fam, db)
            ready, reason = probe_cache[fam]
            if ready:
                row.status = STATUS_UNEVALUATED
                meta = dict(row.meta or {})
                meta.pop("pending_reason", None)
                meta["promoted_from_pending"] = datetime.now(timezone.utc).isoformat()
                row.meta = meta
                promoted_ids.append(row.id)
            else:
                meta = dict(row.meta or {})
                meta["pending_reason"] = reason
                row.meta = meta
                bucket = remaining_by_family.setdefault(
                    fam, {"count": 0, "reason": reason, "names": []}
                )
                bucket["count"] += 1
                if len(bucket["names"]) < 8:
                    bucket["names"].append(row.name)
        await db.commit()

    summary_lines: list[str] = []
    for fam, info in sorted(remaining_by_family.items()):
        line = f"待数据 {info['count']} 个（原因：{info['reason']}） family={fam}"
        summary_lines.append(line)
        logger.info(line)

    if promoted_ids:
        logger.info("promoted pending_data → unevaluated: %d", len(promoted_ids))

    return {
        "promoted": len(promoted_ids),
        "promoted_ids": promoted_ids,
        "remaining_by_family": remaining_by_family,
        "summary": summary_lines,
    }


async def run_factor_eval_job(
    *,
    batch_size: int = _BATCH_SIZE_DEFAULT,
    family: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Job-driven evaluation: batch up to 50, never-evaluated first, by family.

    When start/end omitted, resolve from PG research settings (hot-read).
    """
    from server.plugins.registry import get_plugins
    from server.research import app_settings as settings_svc

    get_plugins(force=False)
    batch_size = max(1, min(int(batch_size), _BATCH_SIZE_CAP))

    promote_info = await promote_pending_data_factors(family=family)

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
        eval_cnt = (
            select(FactorEvaluation.factor_id, func.count().label("n"))
            .group_by(FactorEvaluation.factor_id)
            .subquery()
        )
        q = (
            select(Factor, func.coalesce(eval_cnt.c.n, 0).label("eval_n"))
            .outerjoin(eval_cnt, Factor.id == eval_cnt.c.factor_id)
            .where(Factor.status.notin_([STATUS_PENDING_DATA, "pending_data"]))
        )
        if family:
            q = q.where(Factor.category == family)
        # Never-evaluated (eval_n==0) before re-eval; then oldest updated_at
        q = q.order_by(
            (func.coalesce(eval_cnt.c.n, 0) > 0).asc(),
            Factor.updated_at.asc(),
        ).limit(500)
        result_rows = (await db.execute(q)).all()
        rows = [r[0] for r in result_rows]
        never_eval_ids = {r[0].id for r in result_rows if int(r[1] or 0) == 0}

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
    n_sel = len(selected)
    from server.scheduler.run_context import report_progress

    await report_progress("加载因子", f"评估 0/{n_sel}", 0.0 if n_sel else None, force=True)
    for i, f in enumerate(selected, 1):
        res = await evaluate_and_store_factor(f, start=start_iso, end=end_iso)
        details.append(res)
        written.extend(res.get("evaluation_ids") or [])
        await report_progress(
            f"评估 {i}/{n_sel}",
            f"评估 {i}/{n_sel}",
            (i / n_sel * 100.0) if n_sel else None,
        )

    return {
        "evaluations_written": len(written),
        "evaluation_ids": written,
        "batch_size": batch_size,
        "processed": len(selected),
        "never_evaluated_selected": sum(1 for f in selected if f.id in never_eval_ids),
        "by_family": {k: len(v) for k, v in groups.items()},
        "details": details,
        "window": window_meta,
        "start_date": start_iso,
        "end_date": end_iso,
        "promote": promote_info,
        "pending_data_summary": promote_info.get("summary") or [],
    }
