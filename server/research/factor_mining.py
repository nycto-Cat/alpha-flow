"""Autonomous factor mining loop: mine → evaluate (3-way) → dedup ingest → rank."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.config import get_settings
from server.core.model_provider import ModelProvider, ModelProviderError
from server.core.roles import get_role
from server.core.tools import run_tool
from server.research.alt_factors import ORIGIN_ALT, build_alt_panel, is_alt_expression, parse_alt_expression
from server.research.factor_provenance import PROVENANCE_MINED_LLM
from server.research.expr_eval import apply_expression, attach_forward_returns
from server.research.icir_guard import metrics_from_ic_series as _metrics_from_ic_series
from server.research.expression_engine import (
    ALLOWED_FIELDS,
    ALLOWED_FUNCS,
    FAMILY_TEMPLATES,
    expand_family_candidates,
    validate_expression,
)
from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation, FactorMiningLog

logger = logging.getLogger(__name__)

# Test-segment gate (agents/prompts/quant_researcher.md): |IC|>0.03 & ICIR>0.3 & layer monotonic
PASS_IC = 0.03
PASS_ICIR = 0.3
# Library dedup: |corr| >= 0.7 vs valid factors → duplicate
DUP_CORR = 0.7
# LLM rewrite rounds after initial generation (illegal exprs fed back)
LLM_REWRITE_ROUNDS = 1
ORIGIN_LLM = "llm_mined"
ORIGIN_TEMPLATE = "auto_mined"
MIN_VALID_FACTOR_RATIO = 0.5


def _finite_metric(value: Any) -> float | None:
    """Return float only for real numbers; None/NaN → None (never silent zero)."""
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def _select_best_evaluation(evals: list[Any]) -> Any | None:
    """Pick primary test eval; skip failed rows and NULL ic/icir."""
    chosen = None
    for e in evals:
        meta = (getattr(e, "meta", None) or {}) if e is not None else {}
        if meta.get("status") == "failed":
            continue
        if _finite_metric(getattr(e, "ic", None)) is None:
            continue
        if (meta.get("split") == "test") or meta.get("primary"):
            return e
        if chosen is None:
            chosen = e
    return chosen


def _panel_factor_stats(panel: list[dict[str, Any]]) -> tuple[int, int]:
    total = len(panel)
    valid = 0
    for row in panel:
        if _finite_metric(row.get("factor")) is not None:
            valid += 1
    return valid, total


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
            ev = _select_best_evaluation(list(latest))
            if ev is None:
                continue
            ic_v = _finite_metric(ev.ic)
            if ic_v is None:
                logger.warning("跳过：因子 %s 指标缺失（ic）", f.id)
                continue
            a = abs(ic_v)
            if a > best_abs:
                best_abs = a
                icir_v = _finite_metric(ev.icir)
                best = {"id": f.id, "name": f.name, "ic": ic_v, "icir": icir_v}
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
    from server.research.date_window import resolve_research_window_iso

    start_d, end_d = resolve_research_window_iso(start, end)

    # Alt-data path: platform-native panels (news / announcement / graph / money flow)
    if is_alt_expression(expression):

        from server.storage.db import run_coro_isolated

        panel, mode = run_coro_isolated(
            lambda: build_alt_panel(
                expression, start=start_d, end=end_d, universe=universe, max_instruments=10
            ),
            timeout=180,
        )
        panel = attach_forward_returns(panel, horizon=horizon)
        return panel, mode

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


def _evaluate_from_panel(
    expression: str,
    panel: list[dict[str, Any]],
    *,
    mode: str = "unknown",
    universe: str = "CSI300",
    horizon: int = 5,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Three-way split metrics from a pre-loaded panel (shared by single + batch eval)."""
    valid_n, total_n = _panel_factor_stats(panel)
    if total_n == 0 or valid_n == 0:
        return {
            "ok": False,
            "passed": False,
            "error": "expression produced no valid factor values",
            "expression": expression,
            "dataset_mode": mode,
            "valid_factor_rows": valid_n,
            "panel_rows": total_n,
        }
    ratio = valid_n / total_n
    if ratio < MIN_VALID_FACTOR_RATIO:
        return {
            "ok": False,
            "passed": False,
            "error": f"valid factor ratio {ratio:.1%} below {MIN_VALID_FACTOR_RATIO:.0%}",
            "expression": expression,
            "dataset_mode": mode,
            "valid_factor_rows": valid_n,
            "panel_rows": total_n,
        }

    dates = [str(r.get("date") or "")[:10] for r in panel if _finite_metric(r.get("factor")) is not None]
    train_d, val_d, test_d = _split_dates(dates)

    splits: dict[str, Any] = {}
    for name, dset in (("train", train_d), ("valid", val_d), ("test", test_d)):
        series = _daily_ic(panel, dset)
        m = _metrics_from_ic_series(series)
        layers, sharpe = _layer_annual(panel, dset)
        split_row: dict[str, Any] = {
            "ic": round(float(m["ic"]), 6),
            "icir": round(float(m["icir"]), 6) if m.get("icir") is not None else None,
            "ic_win_rate": round(float(m["ic_win_rate"]), 6),
            "layer_annual": layers,
            "long_short_sharpe": sharpe,
            "ic_series": series,
            "n_days": len(series),
            "monotonic": _layer_monotonic(layers),
        }
        if m.get("icir_guard"):
            split_row["icir_guard"] = m["icir_guard"]
        splits[name] = split_row

    test = splits["test"]
    if int(test.get("n_days") or 0) <= 0:
        return {
            "ok": False,
            "passed": False,
            "error": "test segment has no IC series (insufficient labeled data)",
            "expression": expression,
            "dataset_mode": mode,
            "splits": splits,
        }
    reverse = False
    if is_alt_expression(expression):
        parsed = parse_alt_expression(expression) or {}
        reverse = bool(parsed.get("reverse"))
    ic_v = abs(float(test["ic"]))
    if test.get("icir") is None:
        passed = False
    else:
        icir_v = abs(float(test["icir"])) if reverse else float(test["icir"])
        passed = ic_v >= PASS_IC and icir_v >= PASS_ICIR and bool(test["monotonic"])
    from server.research.date_window import resolve_research_window_iso

    start_iso, end_iso = resolve_research_window_iso(start, end)
    pass_rule = (
        f"test |IC|>{PASS_IC} & |ICIR|>{PASS_ICIR} & layer monotonic (reverse)"
        if reverse
        else f"test |IC|>{PASS_IC} & ICIR>{PASS_ICIR} & layer monotonic"
    )
    return {
        "ok": True,
        "passed": passed,
        "expression": expression,
        "universe": universe,
        "horizon": horizon,
        "dataset_mode": mode,
        "splits": splits,
        "ic": test["ic"],
        "icir": test["icir"],
        "ic_win_rate": test["ic_win_rate"],
        "layer_annual": test["layer_annual"],
        "long_short_sharpe": test["long_short_sharpe"],
        "turnover": 0.25,
        "ic_series": test["ic_series"],
        "start_date": start_iso,
        "end_date": end_iso,
        "reverse": reverse,
        "pass_rule": pass_rule,
        "fail_reason": None
        if passed
        else (
            f"测试段未达标：IC={test['ic']}, ICIR={test['icir']}, "
            f"分层单调={test['monotonic']}"
            + ("（反向因子按绝对值判定）" if reverse else "")
        ),
        "panel": panel,
    }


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
    result = _evaluate_from_panel(
        expression,
        panel,
        mode=mode,
        universe=universe,
        horizon=horizon,
        start=start,
        end=end,
    )
    if result.get("ok"):
        result.pop("panel", None)
    return result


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


async def correlation_vs_library(
    expression: str,
    *,
    universe: str = "CSI300",
    cand_vec: list[float] | None = None,
    library_vectors: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare candidate vs valid library; |corr|>0.7 → duplicate.

    When ``cand_vec`` + ``library_vectors`` are supplied, uses memory pearson only
    (no panel reload).
    """
    from server.research.factor_vector_cache import (
        correlation_from_vectors,
        load_cached_vectors,
        load_valid_library_factors,
    )

    if cand_vec is not None and library_vectors is not None:
        return correlation_from_vectors(cand_vec, library_vectors)

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(Factor).where(Factor.status == "valid").limit(40))
        ).scalars().all()
    if not rows:
        return {"duplicate": False, "max_corr": 0.0, "against": None}

    if cand_vec is None:
        cand_panel, _ = _load_panel(expression, start=None, end=None, universe=universe, horizon=5)
        cand_vec = _factor_vector(cand_panel)
    if len(cand_vec) < 30:
        return {"duplicate": False, "max_corr": 0.0, "against": None, "note": "vector too short"}

    if library_vectors is None:
        lib_rows = rows
        cached = await load_cached_vectors([f.id for f in lib_rows])
        library_vectors = {
            fid: {**meta, "name": meta.get("name") or next((f.name for f in lib_rows if f.id == fid), fid)}
            for fid, meta in cached.items()
        }
        missing = [f for f in lib_rows if f.id not in library_vectors and f.formula]
        if missing:
            best = 0.0
            against: dict[str, Any] | None = None
            for f in missing:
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
            base = correlation_from_vectors(cand_vec, library_vectors)
            if against and (against["corr"] >= DUP_CORR or against["corr"] > base.get("max_corr", 0)):
                if against["corr"] >= (base.get("max_corr") or 0):
                    return {
                        "duplicate": against["corr"] >= DUP_CORR,
                        "max_corr": against["corr"],
                        "against": against,
                    }
            return base

    return correlation_from_vectors(cand_vec, library_vectors)


def all_template_expressions(*, windows: list[int] | None = None) -> set[str]:
    """Expanded FAMILY_TEMPLATES expressions — used to assert LLM novelty."""
    windows = windows or [5, 10, 20, 30, 60]
    out: set[str] = set()
    for fam, tmpls in FAMILY_TEMPLATES.items():
        for tmpl in tmpls:
            for i, n in enumerate(windows):
                m = windows[(i + 2) % len(windows)]
                if m == n:
                    m = windows[(i + 3) % len(windows)]
                try:
                    out.add(tmpl.format(n=n, m=m))
                except (KeyError, ValueError):
                    continue
    return out


def _operator_catalog_text() -> str:
    funcs = ", ".join(sorted(f for f in ALLOWED_FUNCS if f != "Alt"))
    fields = ", ".join(sorted(ALLOWED_FIELDS))
    return (
        f"允许算子（白名单）：{funcs}\n"
        f"允许字段：{fields}\n"
        "规则：所有窗口/Ref 第二参数必须为正整数；禁止 Ref(x,-k) 及任何负向窗口（未来函数）。\n"
        "语法示例：Corr($close,$volume,20)、Mean($close,10)/$close、"
        "($close-Ref($close,5))/Ref($close,5)、If(Greater($volume,Mean($volume,20)),1,-1)\n"
        "另类因子（origin=alt_data，平台自有数据）：Alt.SentimentMomentum(N)、"
        "Alt.AnnouncementShock(N)、Alt.GraphHeat(N)、Alt.MoneyFlow(N)、"
        "Alt.FlowPriceCorr(N)、Alt.NetInflowRatio(N)、Alt.InflowStreak(N)、"
        "Alt.MainNetRatio(N)；"
        "家族=sentiment_momentum|announcement_shock|graph_heat|money_flow|"
        "flow_price_corr|net_inflow_ratio|inflow_streak|main_net_ratio；"
        "FlowPriceCorr 为反向因子（预期IC为负，按|IC|/|ICIR|判定）"
    )


def _parse_json_array(text: str) -> list[Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    start = raw.find("[")
    end = raw.rfind("]")
    if start < 0 or end < 0 or end <= start:
        # single object → wrap
        obj_s = raw.find("{")
        obj_e = raw.rfind("}")
        if obj_s >= 0 and obj_e > obj_s:
            one = json.loads(raw[obj_s : obj_e + 1])
            return [one] if isinstance(one, dict) else []
        return []
    data = json.loads(raw[start : end + 1])
    return data if isinstance(data, list) else []


def _normalize_llm_item(item: Any, *, default_family: str) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    expr = str(item.get("expression") or item.get("formula") or "").strip()
    if not expr:
        return None
    hyp = str(
        item.get("hypothesis")
        or item.get("rationale")
        or item.get("economics")
        or item.get("reason")
        or ""
    ).strip()
    fam = str(item.get("family") or default_family or "price").strip().lower()
    if fam in ("all", "*", ""):
        fam = "price"
    origin = ORIGIN_LLM
    if is_alt_expression(expr):
        parsed = parse_alt_expression(expr)
        if parsed:
            fam = str(parsed["family"])
            expr = str(parsed["expression"])
            origin = ORIGIN_ALT
            if not hyp:
                hyp = str(parsed.get("hypothesis") or "")
    return {
        "expression": expr,
        "family": fam,
        "rationale": hyp or "（LLM 未给出经济学假设）",
        "hypothesis": hyp or "（LLM 未给出经济学假设）",
        "source": "llm",
        "origin": origin,
    }


async def _recent_attempted_records(days: int = 30, *, limit: int = 80) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(FactorMiningLog)
                .where(FactorMiningLog.created_at >= cutoff)
                .order_by(FactorMiningLog.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    return [
        {
            "expression": r.expression,
            "status": r.status,
            "family": r.family,
            "hash": r.expression_hash,
        }
        for r in rows
    ]


async def _top_valid_factors(limit: int = 10) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Factor).where(Factor.status == "valid").limit(80)
            )
        ).scalars().all()
    scored: list[tuple[float, dict[str, Any]]] = []
    async with factory() as db:
        for f in rows:
            latest = (
                await db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == f.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(12)
                )
            ).scalars().all()
            ev = _select_best_evaluation(list(latest))
            if ev is None:
                continue
            ic_v = _finite_metric(ev.ic)
            if ic_v is None:
                logger.warning("跳过：因子 %s 指标缺失（ic）", f.id)
                continue
            icir_v = _finite_metric(ev.icir)
            scored.append(
                (
                    abs(ic_v),
                    {
                        "id": f.id,
                        "name": f.name,
                        "family": f.category,
                        "expression": f.formula,
                        "ic": ic_v,
                        "icir": icir_v,
                        "origin": getattr(f, "origin", None),
                    },
                )
            )
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored[:limit]]


def _weak_families(top: list[dict[str, Any]], requested: str) -> list[str]:
    all_fams = list(FAMILY_TEMPLATES.keys())
    counts: dict[str, int] = {f: 0 for f in all_fams}
    for t in top:
        fam = str(t.get("family") or "").lower()
        if fam in counts:
            counts[fam] += 1
    ranked = sorted(all_fams, key=lambda f: (counts[f], f))
    if requested not in ("all", "*", ""):
        # still hint weak ones but keep requested first
        others = [f for f in ranked if f != requested]
        return [requested, *others]
    return ranked


def _build_mining_messages(
    *,
    count: int,
    family: str,
    horizon: int,
    recent: list[dict[str, Any]],
    top10: list[dict[str, Any]],
    weak: list[str],
    system_prompt: str,
    rewrite_payload: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    ban_lines = [
        f"- [{r.get('status')}] {r.get('expression')}"
        for r in recent[:40]
        if r.get("expression")
    ] or ["- （近30天无记录）"]
    top_lines = [
        f"- {t.get('name')} | 家族={t.get('family')} | IC={t.get('ic')} | {t.get('expression')}"
        for t in top10
    ] or ["- （库内尚无有效因子）"]
    user = (
        f"请生成 {count} 个可交易截面因子候选（预测未来 {horizon} 日收益）。\n"
        f"目标家族偏好：{family}；优先探索薄弱家族（覆盖少→多）：{', '.join(weak)}。\n\n"
        f"{_operator_catalog_text()}\n\n"
        "近30天已尝试（禁止原样重复）：\n"
        + "\n".join(ban_lines)
        + "\n\n当前有效因子 Top10（勿高度同质化，引导补齐薄弱家族）：\n"
        + "\n".join(top_lines)
        + "\n\n输出要求：只输出 JSON 数组，元素形如\n"
        '{"expression":"Mean($close,10)/$close","family":"ma",'
        '"hypothesis":"短期均线相对位置刻画动量均值回归，对拥挤交易有预测力"}\n'
        "每个候选必须附可读的经济学假设（hypothesis）；不要 markdown。"
    )
    if rewrite_payload:
        user += (
            "\n\n以下候选未通过硬校验，请逐条重写为合法表达式（保持原经济学意图，"
            f"仍输出长度为 {len(rewrite_payload)} 的 JSON 数组）：\n"
            + "\n".join(
                f"- expr={x.get('expression')!r} error={x.get('error')}"
                for x in rewrite_payload
            )
        )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user},
    ]


async def _llm_generate_candidates(
    *,
    count: int,
    family: str,
    horizon: int,
    recent: list[dict[str, Any]],
    top10: list[dict[str, Any]],
    ban_hashes: set[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """LLM channel with validate → rewrite (≤2 rounds)."""
    role = get_role("quant_researcher")
    system_prompt = (
        (role.system_prompt or "你是 AlphaFlow 量化研究员。")
        + "\n\n你正在执行自主因子挖掘。只使用白名单算子/字段，禁止未来函数。"
        "每个候选必须给出经济学假设。"
    )
    weak = _weak_families(top10, family)
    provider = ModelProvider(get_settings())
    meta: dict[str, Any] = {"rounds": 0, "rewrites": 0, "raw_errors": []}

    async def _call(msgs: list[dict[str, str]]) -> list[dict[str, Any]]:
        text = await provider.complete_text(msgs, temperature=0.4, max_tokens=4096)
        try:
            arr = _parse_json_array(text)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            meta["raw_errors"].append(f"json_parse:{exc}")
            nudge = list(msgs) + [
                {
                    "role": "user",
                    "content": "上一次不是合法 JSON 数组。请只输出 JSON 数组，不要解释。",
                }
            ]
            text2 = await provider.complete_text(nudge, temperature=0.0, max_tokens=4096)
            arr = _parse_json_array(text2)
        out: list[dict[str, Any]] = []
        for item in arr:
            norm = _normalize_llm_item(
                item, default_family=family if family not in ("all", "*") else "price"
            )
            if norm:
                out.append(norm)
        return out

    messages = _build_mining_messages(
        count=count,
        family=family,
        horizon=horizon,
        recent=recent,
        top10=top10,
        weak=weak,
        system_prompt=system_prompt,
    )
    try:
        draft = await _call(messages)
    except ModelProviderError as exc:
        raise RuntimeError(f"LLM 不可用: {exc}") from exc
    meta["rounds"] = 1

    def _validate_batch(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ok_list: list[dict[str, Any]] = []
        bad_list: list[dict[str, Any]] = []
        seen: set[str] = set()
        for it in items:
            expr = it["expression"]
            from server.research.expr_canonical import canonical_hash_short

            h = canonical_hash_short(expr)
            if h in ban_hashes or expr in seen:
                bad_list.append({**it, "error": "与近30天已尝试或本批重复"})
                continue
            vv = validate_expression(expr)
            if not vv.get("ok"):
                bad_list.append({**it, "error": vv.get("error") or "校验失败"})
                continue
            if not str(it.get("hypothesis") or it.get("rationale") or "").strip():
                bad_list.append({**it, "error": "缺少经济学假设"})
                continue
            seen.add(expr)
            ok_list.append(it)
        return ok_list, bad_list

    valid, invalid = _validate_batch(draft)
    for _ in range(LLM_REWRITE_ROUNDS):
        if not invalid or len(valid) >= count:
            break
        meta["rewrites"] += 1
        rewrite_msgs = _build_mining_messages(
            count=len(invalid),
            family=family,
            horizon=horizon,
            recent=recent,
            top10=top10,
            weak=weak,
            system_prompt=system_prompt,
            rewrite_payload=invalid,
        )
        try:
            rewritten = await _call(rewrite_msgs)
        except ModelProviderError as exc:
            meta["raw_errors"].append(str(exc))
            break
        meta["rounds"] += 1
        more_ok, still_bad = _validate_batch(rewritten)
        # merge
        have = {v["expression"] for v in valid}
        for m in more_ok:
            if m["expression"] not in have:
                valid.append(m)
                have.add(m["expression"])
        invalid = still_bad

    meta["accepted"] = len(valid)
    meta["rejected_invalid"] = len(invalid)
    return valid[:count], meta


async def mine_factor_candidates(
    family: str = "price",
    count: int = 10,
    horizon: int = 5,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Dual-channel candidate pool: LLM primary, template fallback."""
    count = max(1, min(int(count), 40))
    horizon = max(1, min(int(horizon), 20))
    fam = (family or "price").strip().lower()
    candidates: list[dict[str, Any]] = []
    source = "template"
    llm_meta: dict[str, Any] = {}

    recent = await _recent_attempted_records(30)
    ban_hashes = {str(r.get("hash") or "") for r in recent if r.get("hash")}
    ban_hashes |= await recently_mined_hashes(30)
    top10 = await _top_valid_factors(10)

    if use_llm:
        try:
            llm_cands, llm_meta = await _llm_generate_candidates(
                count=count,
                family=fam,
                horizon=horizon,
                recent=recent,
                top10=top10,
                ban_hashes=ban_hashes,
            )
            candidates.extend(llm_cands)
            if candidates:
                source = "llm"
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM mine channel failed, falling back to templates: %s", exc)
            llm_meta = {"error": str(exc)}

    if len(candidates) < count:
        need = count - len(candidates)
        fill_fam = fam if fam not in ("all", "*") else "price"
        if fam in ("all", "*"):
            # diversify template fill across weak families
            weak = _weak_families(top10, fam)
            per = max(1, need // max(1, len(weak)))
            fill: list[dict[str, Any]] = []
            for wf in weak:
                fill.extend(expand_family_candidates(wf, count=per))
                if len(fill) >= need:
                    break
        else:
            fill = expand_family_candidates(fill_fam, count=need * 2)
        seen = {c["expression"] for c in candidates}
        for c in fill:
            expr = c["expression"]
            from server.research.expr_canonical import canonical_hash_short

            h = canonical_hash_short(expr)
            if expr in seen or h in ban_hashes:
                continue
            cand_origin = ORIGIN_ALT if is_alt_expression(expr) or c.get("origin") == ORIGIN_ALT else ORIGIN_TEMPLATE
            candidates.append(
                {
                    **c,
                    "hypothesis": c.get("rationale"),
                    "origin": cand_origin,
                    "source": "alt_template" if cand_origin == ORIGIN_ALT else "template",
                }
            )
            seen.add(expr)
            if len(candidates) >= count:
                break
        if source == "llm" and any(c.get("source") == "template" for c in candidates):
            source = "llm+template"
        elif source != "llm":
            source = "template"

    return {
        "family": fam,
        "horizon": horizon,
        "source": source,
        "candidates": candidates[:count],
        "count": len(candidates[:count]),
        "llm_meta": llm_meta,
        "top_factors": top10,
        "recent_attempts": len(recent),
    }


def mine_factor_candidates_sync(
    family: str = "price",
    count: int = 10,
    horizon: int = 5,
    *,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Sync wrapper for ToolHandlers (avoids nested event-loop / asyncpg pool poison)."""
    from server.storage.db import run_coro_isolated

    return run_coro_isolated(
        lambda: mine_factor_candidates(
            family=family, count=count, horizon=horizon, use_llm=use_llm
        ),
        timeout=300,
    )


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
    origin: str | None = None,
    source: str | None = None,
    corr_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-ingest passing factors with dedup; always write mining_log."""
    from server.research import factors as factor_svc

    resolved_origin = origin or (
        ORIGIN_LLM if source == "llm" else ORIGIN_TEMPLATE
    )
    hyp = rationale
    expr = str(eval_result.get("expression") or "")
    if is_alt_expression(expr):
        resolved_origin = ORIGIN_ALT
        parsed = parse_alt_expression(expr)
        if parsed and (not family or family in ("all", "*", "price")):
            family = str(parsed["family"])
        if not hyp and parsed:
            hyp = str(parsed.get("hypothesis") or "") or hyp
    if not eval_result.get("ok"):
        lid = await write_mining_log(
            expression=expr,
            status="invalid",
            reason=str(eval_result.get("error") or "invalid"),
            family=family,
            rationale=hyp,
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
            rationale=hyp,
            metrics=eval_result,
            job_run_id=job_run_id,
        )
        return {
            "ingested": False,
            "status": "rejected",
            "mining_log_id": lid,
            "reason": eval_result.get("fail_reason"),
        }

    corr = corr_result
    if corr is None:
        corr = await correlation_vs_library(expr, universe=str(eval_result.get("universe") or "CSI300"))
    if corr.get("duplicate"):
        against = corr.get("against") or {}
        reason = f"与因子 {against.get('name')}({against.get('id')}) 重复，|corr|={against.get('corr')}"
        lid = await write_mining_log(
            expression=expr,
            status="duplicate",
            reason=reason,
            family=family,
            rationale=hyp,
            metrics={**eval_result, "corr": corr},
            job_run_id=job_run_id,
        )
        return {"ingested": False, "status": "duplicate", "mining_log_id": lid, "reason": reason, "against": against}

    # name from expression hash
    short = hashlib.sha1(expr.encode()).hexdigest()[:8]
    if resolved_origin == ORIGIN_ALT:
        prefix = "alt"
    elif resolved_origin == ORIGIN_LLM:
        prefix = "llm"
    else:
        prefix = "auto"
    name = f"{prefix}_{family}_{short}"
    f = await factor_svc.upsert_factor(
        name=name,
        category=family,
        formula=expr,
        universe=str(eval_result.get("universe") or "CSI300"),
        origin=resolved_origin,
        meta={
            "origin": resolved_origin,
            "provenance": PROVENANCE_MINED_LLM,
            "rationale": hyp,
            "hypothesis": hyp,
            "source": source
            or (
                "alt"
                if resolved_origin == ORIGIN_ALT
                else ("llm" if resolved_origin == ORIGIN_LLM else "template")
            ),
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
            row.origin = resolved_origin
            await db.commit()

    splits = eval_result.get("splits") or {}
    # Store three evaluations for UI curves
    for split_name in ("train", "valid", "test"):
        sp = splits.get(split_name) or {}
        ic_v = _finite_metric(sp.get("ic"))
        icir_v = _finite_metric(sp.get("icir"))
        if ic_v is None or icir_v is None:
            logger.warning(
                "跳过：因子 %s 指标缺失（split=%s ic=%s icir=%s）",
                f["id"],
                split_name,
                sp.get("ic"),
                sp.get("icir"),
            )
            continue
        win_v = _finite_metric(sp.get("ic_win_rate"))
        sharpe_v = _finite_metric(sp.get("long_short_sharpe"))
        await factor_svc.import_evaluation(
            factor_id=f["id"],
            start_date=str(eval_result.get("start_date")),
            end_date=str(eval_result.get("end_date")),
            ic=ic_v,
            icir=icir_v,
            ic_win_rate=win_v if win_v is not None else 0.0,
            layer_annual=list(sp.get("layer_annual") or []),
            long_short_sharpe=sharpe_v if sharpe_v is not None else 0.0,
            turnover=0.25,
            ic_series=list(sp.get("ic_series") or []),
            meta={
                "split": split_name,
                "origin": resolved_origin,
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
            meta["origin"] = resolved_origin
            meta["rationale"] = hyp
            meta["hypothesis"] = hyp
            # Benchmark vs strongest qlib_builtin in same family
            bench = await _builtin_benchmark_ic(family)
            test_ic_v = _finite_metric(eval_result.get("ic"))
            bench_ic_v = _finite_metric((bench or {}).get("ic"))
            beats = bool(
                test_ic_v is not None
                and bench_ic_v is not None
                and bench_ic_v > 0
                and abs(test_ic_v) > bench_ic_v * 1.1
            )
            meta["beats_benchmark"] = beats
            meta["benchmark"] = bench
            if beats and test_ic_v is not None and bench_ic_v is not None:
                meta["benchmark_note"] = (
                    f"超越同家族基准 {bench.get('name')}："
                    f"|IC| {abs(test_ic_v):.4f} > {bench_ic_v:.4f}*1.1"
                )
            row.meta = meta
            if hasattr(row, "origin"):
                row.origin = resolved_origin
            await db.commit()
            f = _factor_brief(row)

    lid = await write_mining_log(
        expression=expr,
        status="accepted",
        reason="测试段达标且未与库内因子高度相关",
        family=family,
        rationale=hyp,
        metrics=eval_result,
        job_run_id=job_run_id,
        factor_id=f["id"],
    )
    return {"ingested": True, "status": "accepted", "factor": f, "mining_log_id": lid, "origin": resolved_origin}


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


async def check_mining_data_health() -> dict[str, Any]:
    """Preflight qlib freshness + stock_daily archive; never blocks the job."""
    from sqlalchemy import func

    from server.plugins.qlib_bridge import resolve_prediction_score_day
    from server.research.composite import assert_qlib_fresh_for_prediction
    from server.storage.models import StockDaily

    fresh, reason, qlib_last = assert_qlib_fresh_for_prediction()
    expected = resolve_prediction_score_day()
    factory = get_session_factory()
    async with factory() as db:
        stock_n = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(StockDaily)
                    .where(StockDaily.trade_date == expected)
                )
            ).scalar()
            or 0
        )
    degraded = (not fresh) or stock_n < 100
    notes: list[str] = []
    if not fresh:
        notes.append(reason)
    if stock_n < 100:
        notes.append(f"stock_daily 归档不足：{expected.isoformat()} 仅 {stock_n} 条")
    return {
        "degraded_data": degraded,
        "qlib_fresh": fresh,
        "qlib_reason": reason,
        "qlib_last": qlib_last.isoformat() if qlib_last else None,
        "expected_coverage": expected.isoformat(),
        "stock_daily_count": stock_n,
        "degraded_note": "；".join(notes) if notes else None,
    }


def pre_deduplicate_candidates(
    candidates: list[dict[str, Any]],
    *,
    ban_hashes: set[str],
    library_hashes: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Canonical-hash dedup before any panel work."""
    from server.research.expr_canonical import canonical_hash_short

    survivors: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    batch_seen: set[str] = set()
    for c in candidates:
        expr = str(c.get("expression") or "")
        if not expr:
            continue
        h = canonical_hash_short(expr)
        if h in ban_hashes or h in library_hashes or h in batch_seen:
            skipped.append({**c, "pre_dedup_reason": "canonical_duplicate", "canonical_hash": h})
            continue
        batch_seen.add(h)
        survivors.append(c)
    return survivors, skipped


async def run_mining_job(*, max_candidates: int = 20, family: str = "all") -> dict[str, Any]:
    """Nightly mine → batch evaluate → gate+dedup → ingest (observable funnel)."""
    from server.research.date_window import resolve_research_window_iso
    from server.research.expr_canonical import canonical_hash_short
    from server.research.factor_eval_batch import (
        evaluate_expressions_batch,
        load_panels_batch,
        vectors_from_panels,
    )
    from server.research.factor_vector_cache import (
        correlation_from_vectors,
        load_cached_vectors,
        load_library_canonical_hashes,
        load_valid_library_factors,
        refresh_vectors_from_panels,
    )

    job_run_id = uuid4().hex
    t_job = time.perf_counter()

    from server.scheduler.run_context import report_progress

    data_health = await check_mining_data_health()

    t_mine = time.perf_counter()
    llm_request = max(1, int(max_candidates * 1.5))
    mined = await mine_factor_candidates(
        family=family,
        count=llm_request,
        horizon=5,
        use_llm=True,
    )
    candidates = list(mined.get("candidates") or [])
    template_set = all_template_expressions()

    llm_first = [c for c in candidates if c.get("source") == "llm"]
    tmpl_rest = [c for c in candidates if c.get("source") != "llm"]
    ordered = llm_first + tmpl_rest
    filtered: list[dict[str, Any]] = []
    seen_expr: set[str] = set()
    for c in ordered:
        expr = str(c.get("expression") or "")
        if not expr or expr in seen_expr:
            continue
        seen_expr.add(expr)
        filtered.append(c)
        if len(filtered) >= max_candidates:
            break
    mine_ms = round((time.perf_counter() - t_mine) * 1000)
    await report_progress("LLM 生成候选", f"候选 {len(filtered)} 个", None, force=True)

    recent = await _recent_attempted_records(30)
    ban_hashes = {str(r.get("hash") or "") for r in recent if r.get("hash")}
    ban_hashes |= await recently_mined_hashes(30)
    library_hashes = await load_library_canonical_hashes()

    t_pre = time.perf_counter()
    survivors, pre_skipped = pre_deduplicate_candidates(
        filtered, ban_hashes=ban_hashes, library_hashes=library_hashes
    )
    pre_dedup_ms = round((time.perf_counter() - t_pre) * 1000)
    await report_progress(
        "规范化去重",
        f"预去重后 {len(survivors)} 个",
        None,
        force=True,
    )

    lib_factors = await load_valid_library_factors()
    lib_by_id = {f.id: f for f in lib_factors}
    lib_formulas = {f.id: str(f.formula) for f in lib_factors if f.formula}

    start_iso, end_iso = resolve_research_window_iso(None, None)
    vector_date = end_iso[:10]

    all_exprs = list(dict.fromkeys(
        [str(c.get("expression") or "") for c in survivors if c.get("expression")]
        + [f for f in lib_formulas.values() if f]
    ))

    t_eval = time.perf_counter()
    panels, modes = load_panels_batch(all_exprs, universe="CSI300", horizon=5)
    lib_panels = {fid: panels.get(form, []) for fid, form in lib_formulas.items() if form in panels}
    await refresh_vectors_from_panels(lib_panels, vector_date=vector_date)
    library_vectors = await load_cached_vectors(list(lib_by_id.keys()))
    for fid, form in lib_formulas.items():
        if fid in library_vectors:
            library_vectors[fid]["name"] = lib_by_id[fid].name
        elif form in panels:
            vec = _factor_vector(panels[form])
            if len(vec) >= 10:
                library_vectors[fid] = {"vector": vec, "vector_date": vector_date, "name": lib_by_id[fid].name}

    cand_exprs = [str(c.get("expression") or "") for c in survivors]
    eval_results = evaluate_expressions_batch(
        cand_exprs,
        universe="CSI300",
        horizon=5,
        panels=panels,
        modes=modes,
        verify_single_tolerance=None,
    )
    cand_vectors = vectors_from_panels({e: panels.get(e, []) for e in cand_exprs})
    eval_ms = round((time.perf_counter() - t_eval) * 1000)
    await report_progress("批量评估", f"评估 {len(cand_exprs)} 个表达式", None, force=True)

    t_dedup = time.perf_counter()
    corr_by_expr: dict[str, dict[str, Any]] = {}
    for c in survivors:
        expr = str(c.get("expression") or "")
        ev = eval_results.get(expr) or {}
        if not ev.get("ok") or not ev.get("passed"):
            continue
        vec = cand_vectors.get(expr) or []
        corr_by_expr[expr] = correlation_from_vectors(vec, library_vectors)
    dedup_ms = round((time.perf_counter() - t_dedup) * 1000)
    await report_progress("相关性筛选", f"通过相关性 {len(corr_by_expr)} 个", None, force=True)

    accepted = 0
    rejected = 0
    duplicates = int(len(pre_skipped))
    invalid = 0
    errors = 0
    details: list[dict[str, Any]] = []

    for skip in pre_skipped:
        expr = str(skip.get("expression") or "")
        hyp = str(skip.get("hypothesis") or skip.get("rationale") or "").strip()
        lid = await write_mining_log(
            expression=expr,
            status="duplicate",
            reason="canonical 预去重：与库/历史/本批重复",
            family=str(skip.get("family") or "price"),
            rationale=hyp or None,
            metrics={"canonical_hash": skip.get("canonical_hash"), "stage": "pre_dedup"},
            job_run_id=job_run_id,
        )
        details.append(
            {
                "expression": expr,
                "source": skip.get("source"),
                "hypothesis": hyp,
                "stage": "pre_dedup",
                "ingested": False,
                "status": "duplicate",
                "mining_log_id": lid,
            }
        )

    t_ingest = time.perf_counter()
    for c in survivors:
        hyp = str(c.get("hypothesis") or c.get("rationale") or "").strip()
        expr = str(c.get("expression") or "")
        try:
            ev = eval_results.get(expr) or {
                "ok": False,
                "passed": False,
                "error": "missing batch eval",
                "expression": expr,
            }
            corr_result = corr_by_expr.get(expr)
            res = await ingest_if_passed(
                ev,
                rationale=hyp or None,
                family=str(c.get("family") or "price"),
                job_run_id=job_run_id,
                origin=str(
                    c.get("origin")
                    or (
                        ORIGIN_ALT
                        if is_alt_expression(expr)
                        else (ORIGIN_LLM if c.get("source") == "llm" else ORIGIN_TEMPLATE)
                    )
                ),
                source=str(c.get("source") or "template"),
                corr_result=corr_result,
            )
        except Exception as exc:  # noqa: BLE001
            errors += 1
            invalid += 1
            logger.warning("factor mining skip %s: %s", expr[:80], exc, exc_info=True)
            lid = await write_mining_log(
                expression=expr,
                status="invalid",
                reason=f"{type(exc).__name__}: {exc}",
                family=str(c.get("family") or "price"),
                rationale=hyp or None,
                metrics={"error": str(exc)},
                job_run_id=job_run_id,
            )
            res = {"ingested": False, "status": "invalid", "mining_log_id": lid, "reason": str(exc)}
        st = res.get("status")
        if st == "accepted":
            accepted += 1
        elif st == "duplicate":
            duplicates += 1
        elif st == "invalid":
            invalid += 1
        else:
            rejected += 1
        details.append(
            {
                "expression": c["expression"],
                "source": c.get("source"),
                "hypothesis": hyp,
                "in_family_templates": c["expression"] in template_set,
                "canonical_hash": canonical_hash_short(expr),
                **res,
            }
        )
    ingest_ms = round((time.perf_counter() - t_ingest) * 1000)

    factory = get_session_factory()
    async with factory() as db:
        all_f = (await db.execute(select(Factor))).scalars().all()
    valid_n = sum(1 for f in all_f if f.status == "valid")
    decayed_n = sum(1 for f in all_f if f.status == "decayed")
    llm_n = sum(1 for f in all_f if getattr(f, "origin", None) == ORIGIN_LLM)
    alt_n = sum(1 for f in all_f if getattr(f, "origin", None) == ORIGIN_ALT)
    health = {
        "total": len(all_f),
        "valid": valid_n,
        "decayed": decayed_n,
        "unevaluated": len(all_f) - valid_n - decayed_n,
        "valid_ratio": round(valid_n / len(all_f), 3) if all_f else 0.0,
        "llm_mined": llm_n,
        "alt_data": alt_n,
    }

    passed_gate = sum(1 for e in eval_results.values() if e.get("passed"))
    funnel = {
        "mined": len(filtered),
        "after_pre_dedup": len(survivors),
        "pre_dedup_skipped": len(pre_skipped),
        "eval_ok": sum(1 for e in eval_results.values() if e.get("ok")),
        "passed_gate": passed_gate,
        "corr_dedup_ready": len(corr_by_expr),
        "ingested": accepted,
    }
    timing_ms = {
        "mine_ms": mine_ms,
        "pre_dedup_ms": pre_dedup_ms,
        "eval_ms": eval_ms,
        "dedup_ms": dedup_ms,
        "ingest_ms": ingest_ms,
        "total_ms": round((time.perf_counter() - t_job) * 1000),
    }

    return {
        "job_run_id": job_run_id,
        "mine_source": mined.get("source"),
        "llm_meta": mined.get("llm_meta") or {},
        "candidates": len(filtered),
        "accepted": accepted,
        "rejected": rejected,
        "duplicates": duplicates,
        "invalid": invalid,
        "errors": errors,
        "health": health,
        "details": details,
        "funnel": funnel,
        "timing_ms": timing_ms,
        "degraded_data": bool(data_health.get("degraded_data")),
        "data_health": data_health,
    }
