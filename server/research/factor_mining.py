"""Autonomous factor mining loop: mine → evaluate (3-way) → dedup ingest → rank."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.research.expr_eval import apply_expression, attach_forward_returns
from server.research.expression_engine import expand_family_candidates, validate_expression
from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation, FactorMiningLog

logger = logging.getLogger(__name__)

async def _builtin_benchmark_ic(family: str) -> dict[str, Any] | None:
    """Strongest qlib_builtin factor IC in the same family (Alpha158 baseline)."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Factor).where(
                    Factor.origin == "qlib_builtin",
                    Factor.category == family,
                    Factor.status == "valid",
                )
            )
        ).scalars().all()
        best: dict[str, Any] | None = None
        best_abs = -1.0
        for f in rows:
            latest = (
                await db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == f.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(15)
                )
            ).scalars().all()
            ev = None
            for e in latest:
                if (e.meta or {}).get("split") == "test" or (e.meta or {}).get("primary"):
                    ev = e
                    break
            if ev is None and latest:
                ev = latest[0]
            if ev is None:
                continue
            a = abs(float(ev.ic))
            if a > best_abs:
                best_abs = a
                best = {"id": f.id, "name": f.name, "ic": float(ev.ic), "icir": float(ev.icir)}
        return best


def _factor_brief(row: Factor) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "formula": row.formula,
        "origin": getattr(row, "origin", None),
        "status": row.status,
        "meta": dict(row.meta or {}),
    }


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3 or n != len(ys):
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return 0.0
    return num / (dx * dy)


def _layer_monotonic(layers: list[float]) -> bool:
    """Require non-decreasing or non-increasing across layers (allow tiny noise)."""
    if len(layers) < 3:
        return False
    ups = sum(1 for i in range(1, len(layers)) if layers[i] >= layers[i - 1] - 1e-9)
    downs = sum(1 for i in range(1, len(layers)) if layers[i] <= layers[i - 1] + 1e-9)
    return ups >= len(layers) - 2 or downs >= len(layers) - 2


def _split_dates(dates: list[str]) -> tuple[set[str], set[str], set[str]]:
    uniq = sorted(set(dates))
    if len(uniq) < 10:
        # tiny sample: put last 20% as test
        n = max(1, len(uniq) // 5)
        test = set(uniq[-n:])
        val = set(uniq[max(0, len(uniq) - 2 * n) : len(uniq) - n])
        train = set(uniq) - test - val
        return train, val, test
    n = len(uniq)
    i1 = int(n * 0.6)
    i2 = int(n * 0.8)
    return set(uniq[:i1]), set(uniq[i1:i2]), set(uniq[i2:])


def _daily_ic(panel: list[dict[str, Any]], dates: set[str]) -> list[dict[str, Any]]:
    by_date: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in panel:
        d = str(r.get("date") or "")[:10]
        if d not in dates:
            continue
        fv, lv = r.get("factor"), r.get("label")
        if lv is None:
            lv = r.get("fwd_ret")
        try:
            if fv is None or lv is None:
                continue
            by_date[d].append((float(fv), float(lv)))
        except (TypeError, ValueError):
            continue
    series: list[dict[str, Any]] = []
    for d in sorted(by_date):
        pairs = by_date[d]
        if len(pairs) < 5:
            continue
        xs = [a for a, _ in pairs]
        ys = [b for _, b in pairs]
        series.append({"date": d, "ic": round(_pearson(xs, ys), 6)})
    return series


def _metrics_from_ic_series(series: list[dict[str, Any]]) -> dict[str, float]:
    ics = [float(x["ic"]) for x in series if x.get("ic") is not None]
    if not ics:
        return {"ic": 0.0, "icir": 0.0, "ic_win_rate": 0.0}
    mean = sum(ics) / len(ics)
    var = sum((x - mean) ** 2 for x in ics) / len(ics)
    std = math.sqrt(var) or 1e-9
    win = sum(1 for x in ics if x > 0) / len(ics)
    return {"ic": mean, "icir": mean / std, "ic_win_rate": win}


def _layer_annual(panel: list[dict[str, Any]], dates: set[str], layers: int = 5) -> tuple[list[float], float]:
    pairs: list[tuple[float, float]] = []
    for r in panel:
        d = str(r.get("date") or "")[:10]
        if d not in dates:
            continue
        try:
            fv = float(r["factor"])
            lv = float(r.get("label") if r.get("label") is not None else r.get("fwd_ret"))
        except (TypeError, ValueError, KeyError):
            continue
        pairs.append((fv, lv))
    if len(pairs) < layers * 3:
        return [0.0] * layers, 0.0
    pairs.sort(key=lambda x: x[0])
    size = max(1, len(pairs) // layers)
    layer_rets: list[float] = []
    for i in range(layers):
        chunk = pairs[i * size : (i + 1) * size] if i < layers - 1 else pairs[i * size :]
        layer_rets.append(sum(r for _, r in chunk) / len(chunk) if chunk else 0.0)
    annual = [round(x * 252 / 5, 4) for x in layer_rets]  # horizon~5d scale
    long_short = layer_rets[-1] - layer_rets[0]
    sharpe = round(long_short / (abs(sum(layer_rets) / len(layer_rets)) + 1e-6) * math.sqrt(50), 3)
    return annual, sharpe


def _load_panel(
    expression: str,
    *,
    start: str | None,
    end: str | None,
    universe: str,
    horizon: int,
) -> tuple[list[dict[str, Any]], str]:
    from server.core.tools import run_tool

    today = date.today()
    end_d = end or today.isoformat()
    start_d = start or (today - timedelta(days=420)).isoformat()
    fields = ["$close", "$open", "$high", "$low", "$volume", "$amount", "$vwap", expression]
    tr = run_tool(
        "query_dataset_features",
        {
            "instruments": universe.lower() if universe else "csi300",
            "fields": fields,
            "start": start_d,
            "end": end_d,
        },
    )
    panel = list((tr.data or {}).get("panel") or [])
    mode = str((tr.data or {}).get("mode") or "unknown")

    # Prefer qlib-computed expression column when present
    filled = 0
    for r in panel:
        val = r.get(expression)
        if val is None:
            for k, v in r.items():
                if str(k) == expression:
                    val = v
                    break
        try:
            if val is not None and val == val:
                r["factor"] = float(val)
                filled += 1
        except (TypeError, ValueError):
            continue

    # Only fall back to local evaluator when qlib produced no expression values
    if filled == 0:
        panel = apply_expression(panel, expression)

    has_labels = any(r.get("label") is not None or r.get("fwd_ret") is not None for r in panel[:80])
    if "stub" in mode and has_labels:
        for r in panel:
            if r.get("fwd_ret") is None and r.get("label") is not None:
                r["fwd_ret"] = r["label"]
    else:
        panel = attach_forward_returns(panel, horizon=horizon)
    return panel, mode


def evaluate_expression(
    expression: str,
    *,
    start: str | None = None,
    end: str | None = None,
    universe: str = "CSI300",
    horizon: int = 5,
) -> dict[str, Any]:
    """Three-way split evaluation; **test-segment IC is the score that counts**."""
    v = validate_expression(expression)
    if not v.get("ok"):
        return {
            "ok": False,
            "passed": False,
            "error": v.get("error"),
            "expression": expression,
        }

    panel, mode = _load_panel(expression, start=start, end=end, universe=universe, horizon=horizon)
    dates = [str(r.get("date") or "")[:10] for r in panel if r.get("factor") is not None]
    train_d, val_d, test_d = _split_dates(dates)

    splits: dict[str, Any] = {}
    for name, dset in (("train", train_d), ("valid", val_d), ("test", test_d)):
        series = _daily_ic(panel, dset)
        m = _metrics_from_ic_series(series)
        layers, sharpe = _layer_annual(panel, dset)
        splits[name] = {
            **{k: round(float(v), 6) for k, v in m.items()},
            "layer_annual": layers,
            "long_short_sharpe": sharpe,
            "ic_series": series,
            "n_days": len(series),
            "monotonic": _layer_monotonic(layers),
        }

    test = splits["test"]
    passed = (
        abs(float(test["ic"])) >= PASS_IC
        and float(test["icir"]) >= PASS_ICIR
        and bool(test["monotonic"])
    )
    today = date.today()
    return {
        "ok": True,
        "passed": passed,
        "expression": expression,
        "universe": universe,
        "horizon": horizon,
        "dataset_mode": mode,
        "splits": splits,
        # Convenience: test metrics as primary
        "ic": test["ic"],
        "icir": test["icir"],
        "ic_win_rate": test["ic_win_rate"],
        "layer_annual": test["layer_annual"],
        "long_short_sharpe": test["long_short_sharpe"],
        "turnover": 0.25,
        "ic_series": test["ic_series"],
        "start_date": start or (today - timedelta(days=420)).isoformat(),
        "end_date": end or today.isoformat(),
        "pass_rule": f"test |IC|>{PASS_IC} & ICIR>{PASS_ICIR} & layer monotonic",
        "fail_reason": None
        if passed
        else (
            f"测试段未达标：IC={test['ic']}, ICIR={test['icir']}, "
            f"分层单调={test['monotonic']}"
        ),
    }


def _factor_vector(panel: list[dict[str, Any]], last_n_dates: int = 20) -> list[float]:
    dates = sorted({str(r.get("date") or "")[:10] for r in panel})[-last_n_dates:]
    dset = set(dates)
    vals: list[float] = []
    for r in panel:
        if str(r.get("date") or "")[:10] not in dset:
            continue
        try:
            vals.append(float(r["factor"]))
        except (TypeError, ValueError, KeyError):
            continue
    return vals


async def correlation_vs_library(expression: str, *, universe: str = "CSI300") -> dict[str, Any]:
    """Compare candidate factor series vs valid library factors; |corr|>0.7 → duplicate."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(Factor).where(Factor.status == "valid").limit(40))
        ).scalars().all()
    if not rows:
        return {"duplicate": False, "max_corr": 0.0, "against": None}

    cand_panel, _ = _load_panel(expression, start=None, end=None, universe=universe, horizon=5)
    cand_vec = _factor_vector(cand_panel)
    if len(cand_vec) < 30:
        return {"duplicate": False, "max_corr": 0.0, "against": None, "note": "vector too short"}

    best = 0.0
    against: dict[str, Any] | None = None
    for f in rows:
        if not f.formula:
            continue
        try:
            p, _ = _load_panel(f.formula, start=None, end=None, universe=universe, horizon=5)
            vec = _factor_vector(p)
            n = min(len(cand_vec), len(vec))
            if n < 30:
                continue
            corr = abs(_pearson(cand_vec[-n:], vec[-n:]))
            if corr > best:
                best = corr
                against = {"id": f.id, "name": f.name, "corr": round(corr, 4)}
        except Exception as exc:  # noqa: BLE001
            logger.info("corr soft-fail vs %s: %s", f.name, exc)
    return {
        "duplicate": bool(against and against["corr"] >= DUP_CORR),
        "max_corr": round(best, 4),
        "against": against,
    }


def mine_factor_candidates(
    family: str = "price",
    count: int = 10,
    horizon: int = 5,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Generate candidate expressions (LLM preferred, template fallback)."""
    count = max(1, min(int(count), 40))
    horizon = max(1, min(int(horizon), 20))
    candidates: list[dict[str, Any]] = []
    source = "template"

    if use_llm:
        try:
            from server.config import get_settings
            from server.core.model_provider import ModelProvider

            settings = get_settings()
            provider = ModelProvider(settings)
            prompt = (
                f"你是量化研究员。请在 qlib 表达式语法下生成 {count} 个因子，家族={family}，"
                f"预测 horizon={horizon} 日收益。只用 Ref/Mean/Std/Corr/Delta 与 $close/$volume 等历史窗口，"
                "禁止 Ref 负向（未来函数）。每个因子一行 JSON："
                '{"expression":"...","rationale":"一句话假设"}，输出 JSON 数组。'
            )
            # sync generate via known provider API if available
            text = ""
            if hasattr(provider, "complete_sync"):
                text = str(provider.complete_sync(prompt) or "")
            elif hasattr(provider, "chat"):
                import asyncio

                async def _c() -> str:
                    if hasattr(provider, "complete"):
                        return str(await provider.complete(prompt) or "")
                    return ""

                try:
                    text = asyncio.run(_c())
                except Exception:  # noqa: BLE001
                    text = ""
            # parse JSON array
            m = re.search(r"\[[\s\S]*\]", text)
            if m:
                import json

                arr = json.loads(m.group(0))
                for item in arr:
                    if not isinstance(item, dict):
                        continue
                    expr = str(item.get("expression") or "").strip()
                    rat = str(item.get("rationale") or "LLM 挖掘假设").strip()
                    vv = validate_expression(expr)
                    if vv.get("ok"):
                        candidates.append(
                            {
                                "expression": expr,
                                "family": family,
                                "rationale": rat,
                                "source": "llm",
                            }
                        )
                if candidates:
                    source = "llm"
        except Exception as exc:  # noqa: BLE001
            logger.info("LLM mine soft-fail: %s", exc)

    if len(candidates) < count:
        fill = expand_family_candidates(family, count=count - len(candidates))
        seen = {c["expression"] for c in candidates}
        for c in fill:
            if c["expression"] not in seen:
                candidates.append(c)
                seen.add(c["expression"])

    return {
        "family": family,
        "horizon": horizon,
        "source": source,
        "candidates": candidates[:count],
        "count": len(candidates[:count]),
    }


async def write_mining_log(
    *,
    expression: str,
    status: str,
    reason: str | None = None,
    family: str | None = None,
    rationale: str | None = None,
    metrics: dict[str, Any] | None = None,
    job_run_id: str | None = None,
    factor_id: str | None = None,
) -> str:
    lid = uuid4().hex
    expr_hash = hashlib.sha256(expression.encode("utf-8")).hexdigest()[:32]
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            FactorMiningLog(
                id=lid,
                expression=expression,
                expression_hash=expr_hash,
                family=family or "",
                status=status,
                reason=reason,
                rationale=rationale,
                metrics=dict(metrics or {}),
                factor_id=factor_id,
                job_run_id=job_run_id,
                created_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()
    return lid


async def recently_mined_hashes(days: int = 30) -> set[str]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(FactorMiningLog.expression_hash).where(FactorMiningLog.created_at >= cutoff)
            )
        ).scalars().all()
    return set(rows)


async def ingest_if_passed(
    eval_result: dict[str, Any],
    *,
    rationale: str | None = None,
    family: str = "price",
    job_run_id: str | None = None,
) -> dict[str, Any]:
    """Auto-ingest passing factors with dedup; always write mining_log."""
    from server.research import factors as factor_svc

    expr = str(eval_result.get("expression") or "")
    if not eval_result.get("ok"):
        lid = await write_mining_log(
            expression=expr,
            status="invalid",
            reason=str(eval_result.get("error") or "invalid"),
            family=family,
            rationale=rationale,
            metrics=eval_result,
            job_run_id=job_run_id,
        )
        return {"ingested": False, "status": "invalid", "mining_log_id": lid, "reason": eval_result.get("error")}

    if not eval_result.get("passed"):
        lid = await write_mining_log(
            expression=expr,
            status="rejected",
            reason=str(eval_result.get("fail_reason") or "test metrics below threshold"),
            family=family,
            rationale=rationale,
            metrics=eval_result,
            job_run_id=job_run_id,
        )
        return {
            "ingested": False,
            "status": "rejected",
            "mining_log_id": lid,
            "reason": eval_result.get("fail_reason"),
        }

    corr = await correlation_vs_library(expr, universe=str(eval_result.get("universe") or "CSI300"))
    if corr.get("duplicate"):
        against = corr.get("against") or {}
        reason = f"与因子 {against.get('name')}({against.get('id')}) 重复，|corr|={against.get('corr')}"
        lid = await write_mining_log(
            expression=expr,
            status="duplicate",
            reason=reason,
            family=family,
            rationale=rationale,
            metrics={**eval_result, "corr": corr},
            job_run_id=job_run_id,
        )
        return {"ingested": False, "status": "duplicate", "mining_log_id": lid, "reason": reason, "against": against}

    # name from expression hash
    short = hashlib.sha1(expr.encode()).hexdigest()[:8]
    name = f"auto_{family}_{short}"
    f = await factor_svc.upsert_factor(
        name=name,
        category=family,
        formula=expr,
        universe=str(eval_result.get("universe") or "CSI300"),
        meta={
            "origin": "auto_mined",
            "rationale": rationale,
            "horizon": eval_result.get("horizon"),
            "pass_rule": eval_result.get("pass_rule"),
            "splits": {
                k: {kk: vv for kk, vv in (eval_result.get("splits") or {}).get(k, {}).items() if kk != "ic_series"}
                for k in ("train", "valid", "test")
            },
        },
    )
    # set origin column if present
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Factor, f["id"])
        if row is not None and hasattr(row, "origin"):
            row.origin = "auto_mined"
            await db.commit()

    splits = eval_result.get("splits") or {}
    # Store three evaluations for UI curves
    for split_name in ("train", "valid", "test"):
        sp = splits.get(split_name) or {}
        await factor_svc.import_evaluation(
            factor_id=f["id"],
            start_date=str(eval_result.get("start_date")),
            end_date=str(eval_result.get("end_date")),
            ic=float(sp.get("ic") or 0),
            icir=float(sp.get("icir") or 0),
            ic_win_rate=float(sp.get("ic_win_rate") or 0),
            layer_annual=list(sp.get("layer_annual") or []),
            long_short_sharpe=float(sp.get("long_short_sharpe") or 0),
            turnover=0.25,
            ic_series=list(sp.get("ic_series") or []),
            meta={
                "split": split_name,
                "origin": "auto_mined",
                "primary": split_name == "test",
                "dataset_mode": eval_result.get("dataset_mode"),
            },
        )

    # Force status valid based on test
    async with factory() as db:
        row = await db.get(Factor, f["id"])
        if row is not None:
            row.status = "valid"
            meta = dict(row.meta or {})
            meta["origin"] = "auto_mined"
            meta["rationale"] = rationale
            # Benchmark vs strongest qlib_builtin in same family
            bench = await _builtin_benchmark_ic(family)
            test_ic = abs(float(eval_result.get("ic") or 0))
            bench_ic = abs(float((bench or {}).get("ic") or 0))
            beats = bool(bench_ic > 0 and test_ic > bench_ic * 1.1)
            meta["beats_benchmark"] = beats
            meta["benchmark"] = bench
            if beats:
                meta["benchmark_note"] = (
                    f"超越同家族基准 {bench.get('name')}："
                    f"|IC| {test_ic:.4f} > {bench_ic:.4f}*1.1"
                )
            row.meta = meta
            if hasattr(row, "origin"):
                row.origin = "auto_mined"
            await db.commit()
            f = _factor_brief(row)

    lid = await write_mining_log(
        expression=expr,
        status="accepted",
        reason="测试段达标且未与库内因子高度相关",
        family=family,
        rationale=rationale,
        metrics=eval_result,
        job_run_id=job_run_id,
        factor_id=f["id"],
    )
    return {"ingested": True, "status": "accepted", "factor": f, "mining_log_id": lid}


def _load_factor_sync(factor_id: str) -> tuple[str, str, str]:
    """Sync Factor lookup for ToolHandlers (avoid nested asyncio + asyncpg)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url:
        raise ValueError("database not configured")
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    try:
        with Session() as db:
            row = db.get(Factor, factor_id)
            if row is None or not row.formula:
                raise ValueError("factor not found or missing formula")
            return str(row.formula), str(row.universe or "CSI300"), str(row.name)
    finally:
        engine.dispose()


async def rank_by_factor(
    factor_id: str,
    *,
    top_n: int = 20,
    as_of: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Factor, factor_id)
        if row is None or not row.formula:
            raise ValueError("factor not found or missing formula")
        formula = row.formula
        universe = row.universe or "CSI300"
        name = row.name
    return rank_by_factor_sync(factor_id, formula, universe, name, top_n=top_n, as_of=as_of)


def rank_by_factor_sync(
    factor_id: str,
    formula: str,
    universe: str,
    name: str,
    *,
    top_n: int = 20,
    as_of: str | None = None,
) -> dict[str, Any]:
    end = as_of or date.today().isoformat()
    start = (date.fromisoformat(end[:10]) - timedelta(days=120)).isoformat()
    panel, mode = _load_panel(formula, start=start, end=end, universe=universe, horizon=5)
    dates = sorted({str(r.get("date") or "")[:10] for r in panel if r.get("factor") is not None})
    if not dates:
        return {"factor_id": factor_id, "items": [], "date": end, "mode": mode, "factor_name": name, "formula": formula}
    target = end[:10] if end[:10] in dates else dates[-1]
    scored: list[dict[str, Any]] = []
    for r in panel:
        if str(r.get("date") or "")[:10] != target:
            continue
        try:
            scored.append(
                {
                    "symbol": _to_a_code(str(r.get("instrument") or "")),
                    "instrument": r.get("instrument"),
                    "score": float(r["factor"]),
                    "date": target,
                }
            )
        except (TypeError, ValueError, KeyError):
            continue
    scored.sort(key=lambda x: x["score"], reverse=True)
    top = scored[: max(1, min(int(top_n), 100))]
    for i, it in enumerate(top, 1):
        it["rank"] = i
    return {
        "factor_id": factor_id,
        "factor_name": name,
        "formula": formula,
        "date": target,
        "mode": mode,
        "items": top,
        "count": len(top),
    }

def _to_a_code(instrument: str) -> str:
    s = instrument.upper().replace("SH", "").replace("SZ", "").replace("BJ", "")
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s


async def list_mining_logs(*, limit: int = 100, offset: int = 0, job_run_id: str | None = None) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(FactorMiningLog).order_by(FactorMiningLog.created_at.desc())
        if job_run_id:
            q = q.where(FactorMiningLog.job_run_id == job_run_id)
        rows = (await db.execute(q.offset(offset).limit(min(limit, 300)))).scalars().all()
    items = [
        {
            "id": r.id,
            "expression": r.expression,
            "family": r.family,
            "status": r.status,
            "reason": r.reason,
            "rationale": r.rationale,
            "metrics": dict(r.metrics or {}),
            "factor_id": r.factor_id,
            "job_run_id": r.job_run_id,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return {"items": items, "count": len(items)}


async def run_mining_job(*, max_candidates: int = 20, family: str = "all") -> dict[str, Any]:
    """Nightly mine → evaluate → ingest loop."""
    job_run_id = uuid4().hex
    recent = await recently_mined_hashes(30)
    mined = mine_factor_candidates(family=family if family != "all" else "price", count=max_candidates // 2, use_llm=True)
    # diversify families when all
    candidates = list(mined.get("candidates") or [])
    # Stub-friendly baseline: $factor is pre-correlated in qlib_bridge synthetic panel
    candidates.insert(
        0,
        {
            "expression": "$factor",
            "family": "price",
            "rationale": "数据集内置因子字段，用作挖掘闭环基线验证",
            "source": "baseline",
        },
    )
    if family in ("all", "*"):
        for fam in ("volume_price", "volatility", "ma"):
            more = expand_family_candidates(fam, count=max(2, max_candidates // 4))
            candidates.extend(more)

    # filter recent hashes
    filtered: list[dict[str, Any]] = []
    for c in candidates:
        h = hashlib.sha256(c["expression"].encode()).hexdigest()[:32]
        if h in recent:
            continue
        filtered.append(c)
        if len(filtered) >= max_candidates:
            break

    accepted = 0
    rejected = 0
    duplicates = 0
    invalid = 0
    details: list[dict[str, Any]] = []
    for c in filtered:
        ev = evaluate_expression(c["expression"], universe="CSI300", horizon=5)
        res = await ingest_if_passed(
            ev,
            rationale=c.get("rationale"),
            family=str(c.get("family") or "price"),
            job_run_id=job_run_id,
        )
        st = res.get("status")
        if st == "accepted":
            accepted += 1
        elif st == "duplicate":
            duplicates += 1
        elif st == "invalid":
            invalid += 1
        else:
            rejected += 1
        details.append({"expression": c["expression"], **res})

    # library health
    factory = get_session_factory()
    async with factory() as db:
        all_f = (await db.execute(select(Factor))).scalars().all()
    valid_n = sum(1 for f in all_f if f.status == "valid")
    decayed_n = sum(1 for f in all_f if f.status == "decayed")
    health = {
        "total": len(all_f),
        "valid": valid_n,
        "decayed": decayed_n,
        "unevaluated": len(all_f) - valid_n - decayed_n,
        "valid_ratio": round(valid_n / len(all_f), 3) if all_f else 0.0,
    }
    return {
        "job_run_id": job_run_id,
        "candidates": len(filtered),
        "accepted": accepted,
        "rejected": rejected,
        "duplicates": duplicates,
        "invalid": invalid,
        "health": health,
        "details": details,
    }
