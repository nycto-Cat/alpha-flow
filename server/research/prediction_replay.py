"""Walk-forward T+1 prediction replay (point-in-time, anti-lookahead).

Cadence mirrors live jobs:
  - Factor values @ as-of t (qlib / local panel, PIT)
  - Factor set: replay_mode controls created_at + eval-as-of eligibility
  - Weights: every ``reweight_every`` trading days, recompute IC/ICIR on
    rolling window ending at previous trading day (≤ t-1); |ICIR| L1-normalize;
    greedy corr prune; freeze between reweights
  - Score → Top20; evaluate with t+1 returns (Spearman IC, EW ret, HS300)

Iron rule: parameter/weight adoption accepts **pit** evidence only;
apriori/research are for hypothesis generation and must be re-validated in pit or live.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import numpy as np
from sqlalchemy import select

from server.research.composite import (
    CORR_DROP_THRESHOLD,
    TOP_LONG,
    _to_a_code,
    drop_redundant_factors,
    next_trading_day,
    spearman_ic,
    winsorize_zscore,
)
from server.research.factor_provenance import (
    PROVENANCE_CLASSIC,
    PROVENANCE_MANUAL,
    PROVENANCE_MINED_LLM,
    classify_provenance,
)
from server.research.factors import (
    _CF_FAMILIES,
    _MONEY_FLOW_FAMILIES,
    eval_passes_gate_metrics,
    is_reverse_factor,
)
from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation, PredictionReplayDaily, PredictionReplayRun, StockDaily

logger = logging.getLogger(__name__)

IC_WINDOW_DAYS = 60
DEFAULT_REWEIGHT_EVERY = 20
DEFAULT_FACTOR_LIMIT = 80
REPLAY_MODES = frozenset({"pit", "apriori", "research"})
CAPITAL_FLOW_EXCLUDE = frozenset(_CF_FAMILIES | _MONEY_FLOW_FAMILIES | {"capital_flow", "flow"})

# apriori: classic/manual factors ignore created_at; mined_llm still PIT on created_at
APRIORI_SELECTION_BIAS_NOTE = (
    "mined 因子集受全期选择影响有限：仅 classic/manual 全期可用；"
    "mined_llm 仍按 created_at≤t，污染面小但非零"
)


def _ensure_tools() -> None:
    """CLI / thread contexts must register plugins before run_tool works."""
    try:
        from server.core.tools import sync_demo_tools
        from server.plugins.registry import get_plugins

        get_plugins(force=False)
        sync_demo_tools()
    except Exception as exc:  # noqa: BLE001
        logger.info("replay tool registry soft-fail: %s", exc)


class LookaheadBiasError(ValueError):
    """Raised when an eval window uses information after the allowed cutoff."""


def assert_eval_window_safe(*, as_of: date, window_end: date, prev_trading: date) -> None:
    """Anti-lookahead: factor-eval window max date must be ≤ previous trading day (t-1)."""
    if window_end > prev_trading:
        raise LookaheadBiasError(
            f"lookahead: as_of={as_of.isoformat()} eval_window_end={window_end.isoformat()} "
            f"> prev_trading={prev_trading.isoformat()} (must be ≤ t-1)"
        )
    if window_end >= as_of:
        raise LookaheadBiasError(
            f"lookahead: as_of={as_of.isoformat()} eval_window_end={window_end.isoformat()} "
            f">= as_of (must be strictly before prediction day)"
        )


def normalize_abs_icir_weights(icirs: dict[str, float]) -> dict[str, float]:
    """L1-normalize |ICIR| → weights summing to 1 (empty → {})."""
    raw = {k: abs(float(v)) for k, v in icirs.items() if abs(float(v)) > 1e-12}
    s = sum(raw.values())
    if s < 1e-12:
        return {}
    return {k: v / s for k, v in raw.items()}


def _family_of_factor(row: Factor) -> str:
    return str((row.meta or {}).get("family") or row.category or "other")


def _should_exclude(family: str, exclude_families: list[str] | None) -> bool:
    if not exclude_families:
        return False
    fam = (family or "").strip().lower()
    for ex in exclude_families:
        key = (ex or "").strip().lower()
        if not key:
            continue
        if key in ("capital_flow", "capital_flows", "flow"):
            if fam in {x.lower() for x in CAPITAL_FLOW_EXCLUDE} or "flow" in fam:
                return True
        elif fam == key or fam.startswith(key):
            return True
    return False


def trading_days_between(start: date, end: date) -> list[date]:
    """Qlib calendar days in [start, end]; weekday fallback if qlib unavailable."""
    try:
        from server.plugins.qlib_bridge import ensure_qlib_init

        ok, _ = ensure_qlib_init()
        if ok:
            from qlib.data import D

            cal = list(D.calendar(start_time=start.isoformat(), end_time=end.isoformat()))
            out: list[date] = []
            for pd_ts in cal:
                d = pd_ts.date() if hasattr(pd_ts, "date") else date.fromisoformat(str(pd_ts)[:10])
                if start <= d <= end:
                    out.append(d)
            if out:
                return out
    except Exception as exc:  # noqa: BLE001
        logger.info("trading_days qlib soft-fail: %s", exc)
    out = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def prev_trading_day(days: list[date], t: date) -> date | None:
    for d in reversed(days):
        if d < t:
            return d
    # expand slightly before range
    cand = t - timedelta(days=1)
    while cand.weekday() >= 5:
        cand -= timedelta(days=1)
    return cand if cand < t else None


def resolve_replay_mode(
    *,
    replay_mode: str | None = None,
    ignore_created_at: bool = False,
) -> str:
    """Normalize replay mode; ``ignore_created_at=True`` ≡ ``research`` (backward compat)."""
    if ignore_created_at:
        return "research"
    mode = (replay_mode or "pit").strip().lower()
    if mode not in REPLAY_MODES:
        raise ValueError(f"replay_mode must be one of {sorted(REPLAY_MODES)}, got {replay_mode!r}")
    return mode


def _factor_row_to_meta(f: Factor) -> dict[str, Any]:
    meta = dict(f.meta or {})
    origin = getattr(f, "origin", None) or meta.get("origin") or "manual"
    fam = str(meta.get("family") or f.category or "other")
    provenance = classify_provenance(
        origin=str(origin),
        meta=meta,
        formula=f.formula,
        name=f.name,
    )
    return {
        "id": f.id,
        "name": f.name,
        "formula": f.formula,
        "universe": f.universe or "CSI300",
        "family": fam,
        "created_at": f.created_at.isoformat() if f.created_at else None,
        "provenance": provenance,
        "reverse": is_reverse_factor(meta, category=f.category),
    }


def load_factor_pool(
    as_of: date,
    *,
    exclude_families: list[str] | None = None,
    limit: int = DEFAULT_FACTOR_LIMIT,
    replay_mode: str = "pit",
) -> list[dict[str, Any]]:
    """Candidate factors for replay (no status=valid filter; per-day gate applied later)."""
    from server.storage.db_sync import sync_session

    mode = resolve_replay_mode(replay_mode=replay_mode)
    cutoff = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
    out: list[dict[str, Any]] = []
    with sync_session() as db:
        q = select(Factor).where(Factor.formula.is_not(None))
        if mode == "pit":
            q = q.where(Factor.created_at <= cutoff)
        rows = (
            db.execute(q.order_by(Factor.created_at.asc()).limit(max(1, min(limit, 80))))
        ).scalars().all()
        for f in rows:
            item = _factor_row_to_meta(f)
            if _should_exclude(item["family"], exclude_families):
                continue
            if not item["formula"]:
                continue
            out.append(item)
    return out


def load_eval_asof_index(factor_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """factor_id → evaluations sorted by end_date asc."""
    if not factor_ids:
        return {}
    from server.storage.db_sync import sync_session

    idx: dict[str, list[dict[str, Any]]] = {fid: [] for fid in factor_ids}
    with sync_session() as db:
        rows = (
            db.execute(
                select(FactorEvaluation)
                .where(FactorEvaluation.factor_id.in_(factor_ids))
                .order_by(FactorEvaluation.end_date.asc())
            )
        ).scalars().all()
        for ev in rows:
            idx.setdefault(ev.factor_id, []).append(
                {
                    "end_date": str(ev.end_date)[:10],
                    "ic": ev.ic,
                    "icir": ev.icir,
                    "meta": dict(ev.meta or {}),
                }
            )
    return idx


def factor_created_at_eligible(f: dict[str, Any], t: date, replay_mode: str) -> bool:
    if replay_mode == "research":
        return True
    prov = str(f.get("provenance") or PROVENANCE_MANUAL)
    if replay_mode == "apriori" and prov in (PROVENANCE_CLASSIC, PROVENANCE_MANUAL):
        return True
    ca = f.get("created_at")
    if not ca:
        return True
    return date.fromisoformat(str(ca)[:10]) <= t


def factor_eval_eligible(
    f: dict[str, Any],
    prev_td: date,
    eval_index: dict[str, list[dict[str, Any]]],
) -> bool:
    """Latest evaluation with end_date ≤ prev_td must pass IC/ICIR gate."""
    fid = str(f["id"])
    evs = eval_index.get(fid) or []
    prev_s = prev_td.isoformat()
    latest: dict[str, Any] | None = None
    for ev in evs:
        if str(ev.get("end_date") or "")[:10] > prev_s:
            continue
        if (ev.get("meta") or {}).get("status") == "failed":
            continue
        latest = ev
    if latest is None:
        return False
    reverse = bool(f.get("reverse"))
    return eval_passes_gate_metrics(
        ic=latest.get("ic"),
        icir=latest.get("icir"),
        meta=latest.get("meta"),
        reverse=reverse,
    )


def filter_factors_for_day(
    pool: list[dict[str, Any]],
    *,
    t: date,
    prev_td: date,
    replay_mode: str,
    eval_index: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    mode = resolve_replay_mode(replay_mode=replay_mode)
    out: list[dict[str, Any]] = []
    for f in pool:
        if not factor_created_at_eligible(f, t, mode):
            continue
        if mode in ("pit", "apriori") and not factor_eval_eligible(f, prev_td, eval_index):
            continue
        out.append(f)
    return out


def load_factors_asof(
    as_of: date,
    *,
    exclude_families: list[str] | None = None,
    limit: int = DEFAULT_FACTOR_LIMIT,
    ignore_created_at: bool = False,
    replay_mode: str | None = None,
) -> list[dict[str, Any]]:
    """Factors eligible on ``as_of`` under replay mode (pit default).

    Legacy ``ignore_created_at=True`` ≡ ``research`` mode.
    """
    mode = resolve_replay_mode(replay_mode=replay_mode, ignore_created_at=ignore_created_at)
    pool = load_factor_pool(
        as_of,
        exclude_families=exclude_families,
        limit=limit,
        replay_mode=mode,
    )
    if mode == "research":
        return pool
    prev = as_of - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    eval_index = load_eval_asof_index([str(f["id"]) for f in pool])
    return filter_factors_for_day(
        pool,
        t=as_of,
        prev_td=prev,
        replay_mode=mode,
        eval_index=eval_index,
    )


def _panel_to_factor_cs(panel: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """date → {symbol → factor}."""
    by_date: dict[str, dict[str, float]] = {}
    for r in panel:
        if r.get("factor") is None:
            continue
        d = str(r.get("date") or "")[:10]
        sym = _to_a_code(str(r.get("instrument") or ""))
        if not d or not sym:
            continue
        try:
            by_date.setdefault(d, {})[sym] = float(r["factor"])
        except (TypeError, ValueError):
            continue
    return by_date


def _panel_to_close_cs(panel: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    by_date: dict[str, dict[str, float]] = {}
    for r in panel:
        d = str(r.get("date") or "")[:10]
        sym = _to_a_code(str(r.get("instrument") or ""))
        if not d or not sym:
            continue
        close = r.get("$close")
        if close is None:
            close = r.get("close")
        try:
            if close is not None and close == close:
                by_date.setdefault(d, {})[sym] = float(close)
        except (TypeError, ValueError):
            continue
    return by_date


def normalize_factor_formula(expr: str) -> str:
    """Map common pandas OHLCV snippets to qlib Alpha158-style expressions."""
    e = (expr or "").strip()
    if not e:
        return e
    # close / close.shift(N) - 1  →  $close/Ref($close,N)-1
    m = re.fullmatch(r"close\s*/\s*close\.shift\(\s*(\d+)\s*\)\s*-\s*1", e, re.I)
    if m:
        return f"$close/Ref($close,{m.group(1)})-1"
    m = re.fullmatch(r"close\.shift\(\s*(\d+)\s*\)\s*/\s*close\s*-\s*1", e, re.I)
    if m:
        return f"Ref($close,{m.group(1)})/$close-1"
    m = re.fullmatch(r"close\s*/\s*close\.shift\(\s*(\d+)\s*\)", e, re.I)
    if m:
        return f"$close/Ref($close,{m.group(1)})"
    # open/high/low/volume.shift variants (best-effort)
    for col in ("open", "high", "low", "volume", "vwap"):
        m = re.fullmatch(rf"{col}\s*/\s*{col}\.shift\(\s*(\d+)\s*\)\s*-\s*1", e, re.I)
        if m:
            return f"${col}/Ref(${col},{m.group(1)})-1"
    return e


def is_qlib_batchable(expr: str) -> bool:
    """Reject pandas leftovers / alt-data that must not be sent as D.features fields."""
    from server.research.alt_factors import is_alt_expression

    e = (expr or "").strip()
    if not e or is_alt_expression(e):
        return False
    low = e.lower()
    if ".shift(" in low or ".rolling(" in low:
        return False
    # bare close/open without $
    if re.search(r"(?<![$\w])(close|open|high|low|volume)\b", e, re.I) and "$" not in e:
        return False
    return "$" in e or e[0].isalpha()  # Mean(...)/Slope etc. ok if already qlib


def preload_factor_panels(
    factors: list[dict[str, Any]],
    *,
    start: date,
    end: date,
    universe: str = "CSI300",
    batch_size: int = 6,
) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, Any]]:
    """fid → {date → {sym → factor}}, plus panel_meta (cf estimate share etc.).

    Fast path: one OHLCV pull + batched qlib expression fields (not per-factor D.features).
    Capital-flow Alt.* factors load from PG capital_flows (point-in-time by trade_date).
    """
    from server.plugins.qlib_bridge import query_dataset_features
    from server.research.alt_factors import is_alt_expression, parse_alt_expression
    from server.research.capital_flow_factors import compute_cf_panels_for_specs
    from server.research.expr_eval import apply_expression
    from server.research.factors import _CF_FAMILIES as CF_FAMS

    _ensure_tools()
    load_start = (start - timedelta(days=IC_WINDOW_DAYS * 2 + 30)).isoformat()
    load_end = (end + timedelta(days=10)).isoformat()
    uni = (universe or "CSI300").lower()

    logger.info("replay: loading base OHLCV %s → %s universe=%s", load_start, load_end, uni)
    base_tr = query_dataset_features(
        instruments=uni,
        fields=["$close", "$open", "$high", "$low", "$volume"],
        start=load_start,
        end=load_end,
    )
    base_panel = list((base_tr.data or {}).get("panel") or [])
    if not base_panel:
        logger.warning("replay: empty base OHLCV panel (mode=%s)", (base_tr.data or {}).get("mode"))
    else:
        logger.info("replay: base panel rows=%s", len(base_panel))

    out: dict[str, dict[str, dict[str, float]]] = {}
    batchable: list[tuple[str, str]] = []  # (fid, formula)
    local_only: list[tuple[str, str]] = []
    cf_specs: list[dict[str, Any]] = []
    skipped_alt = 0
    panel_meta: dict[str, Any] = {}

    for f in factors:
        fid = str(f["id"])
        raw = str(f.get("formula") or "")
        formula = normalize_factor_formula(raw)
        if formula != raw:
            logger.info("replay: normalized formula %s: %r → %r", f.get("name"), raw, formula)
            f["formula"] = formula
        parsed = parse_alt_expression(formula)
        if parsed and parsed.get("family") in CF_FAMS:
            cf_specs.append(
                {
                    "id": fid,
                    "family": parsed["family"],
                    "window": int(parsed["window"]),
                    "name": f.get("name"),
                }
            )
            continue
        if is_alt_expression(formula):
            # Non-CF Alt (sentiment/announce/graph/money_flow): still skip in bulk replay
            skipped_alt += 1
            out[fid] = {}
            continue
        if is_qlib_batchable(formula):
            batchable.append((fid, formula))
        else:
            local_only.append((fid, formula))

    for fid, formula in local_only:
        try:
            if not base_panel:
                out[fid] = {}
                continue
            panel = apply_expression([dict(r) for r in base_panel], formula)
            out[fid] = _panel_to_factor_cs(panel)
            logger.info("replay local panel %s dates=%s", fid[:8], len(out[fid]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("replay local fail %s: %s", fid, exc)
            out[fid] = {}

    for i in range(0, len(batchable), max(1, batch_size)):
        chunk = batchable[i : i + batch_size]
        fields = ["$close", "$open", "$high", "$low", "$volume"] + [form for _, form in chunk]
        try:
            tr = query_dataset_features(
                instruments=uni,
                fields=fields,
                start=load_start,
                end=load_end,
            )
            panel = list((tr.data or {}).get("panel") or [])
            mode = str((tr.data or {}).get("mode") or "")
            if not panel or "stub" in mode:
                raise RuntimeError(f"batch empty/stub mode={mode}")
            for fid, form in chunk:
                mini: list[dict[str, Any]] = []
                filled = 0
                for r in panel:
                    nr = {
                        "instrument": r.get("instrument"),
                        "date": r.get("date"),
                        "$close": r.get("$close") or r.get("close"),
                    }
                    val = r.get(form)
                    if val is None:
                        for k, v in r.items():
                            if str(k) == form or str(k).replace(" ", "") == form.replace(" ", ""):
                                val = v
                                break
                    if val is not None:
                        try:
                            fv = float(val)
                            if fv == fv:
                                nr["factor"] = fv
                                filled += 1
                        except (TypeError, ValueError):
                            pass
                    mini.append(nr)
                if filled < 50:
                    if base_panel:
                        applied = apply_expression([dict(r) for r in base_panel], form)
                        out[fid] = _panel_to_factor_cs(applied)
                    else:
                        out[fid] = _panel_to_factor_cs(mini)
                else:
                    out[fid] = _panel_to_factor_cs(mini)
                logger.info(
                    "replay batch panel %s dates=%s filled=%s",
                    fid[:8],
                    len(out[fid]),
                    filled,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("replay batch fail (%s..): %s — falling back per-factor local", chunk[0][0][:8], exc)
            for fid, form in chunk:
                if fid in out and out[fid]:
                    continue
                try:
                    if base_panel:
                        applied = apply_expression([dict(r) for r in base_panel], form)
                        out[fid] = _panel_to_factor_cs(applied)
                    else:
                        out[fid] = {}
                except Exception as exc2:  # noqa: BLE001
                    logger.warning("replay fallback fail %s: %s", fid, exc2)
                    out[fid] = {}

    if cf_specs:
        try:
            cf_panels, cf_meta = compute_cf_panels_for_specs(
                cf_specs, start=start, end=end, universe=universe
            )
            out.update(cf_panels)
            panel_meta["cf"] = cf_meta
            panel_meta["cf_estimate_share"] = cf_meta.get("estimate_share")
            logger.info(
                "replay: CF panels loaded n=%s estimate_share=%s",
                len(cf_specs),
                cf_meta.get("estimate_share"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("replay CF panel load fail: %s", exc)
            for spec in cf_specs:
                out[str(spec["id"])] = {}
            panel_meta["cf_error"] = str(exc)

    if skipped_alt:
        logger.info("replay: skipped %s non-CF Alt.* factors", skipped_alt)
    ok_n = sum(1 for v in out.values() if v)
    logger.info("replay: panels ready ok=%s/%s", ok_n, len(factors))
    panel_meta["skipped_alt_non_cf"] = skipped_alt
    return out, panel_meta


def _family_distribution(factors: list[dict[str, Any]], ids: list[str] | set[str] | None = None) -> dict[str, int]:
    want = set(ids) if ids is not None else None
    dist: dict[str, int] = {}
    for f in factors:
        fid = str(f["id"])
        if want is not None and fid not in want:
            continue
        fam = str(f.get("family") or "other")
        dist[fam] = dist.get(fam, 0) + 1
    return dict(sorted(dist.items(), key=lambda x: (-x[1], x[0])))


def _ab_factor_compare(full_params: dict[str, Any], ncf_params: dict[str, Any]) -> dict[str, Any]:
    """Diff factor sets between AB arms; flag invalid when panels identical."""
    a = set(full_params.get("factor_ids_with_panel") or [])
    b = set(ncf_params.get("factor_ids_with_panel") or [])
    has_meta = (
        "factor_ids_with_panel" in (full_params or {})
        and "factor_ids_with_panel" in (ncf_params or {})
    )
    only_full = sorted(a - b)
    only_ncf = sorted(b - a)
    shared = sorted(a & b)
    intended = (full_params.get("exclude_families") or []) != (ncf_params.get("exclude_families") or [])
    if not has_meta:
        invalid = True
        message = (
            "⚠️ 两臂实际因子集相同（资金流因子未被回放引擎计算），本次对比无效"
            "（历史回放未记录面板因子集，请重新跑 AB）"
        )
    elif intended and not only_full and not only_ncf:
        invalid = True
        message = "⚠️ 两臂实际因子集相同（资金流因子未被回放引擎计算），本次对比无效"
    else:
        invalid = False
        message = None
    return {
        "invalid": invalid,
        "message": message,
        "only_full": only_full,
        "only_no_capital_flow": only_ncf,
        "shared": shared,
        "n_full_with_panel": len(a),
        "n_no_cf_with_panel": len(b),
        "family_distribution_full": full_params.get("family_distribution_with_panel") or {},
        "family_distribution_no_cf": ncf_params.get("family_distribution_with_panel") or {},
        "cf_estimate_share_full": full_params.get("cf_estimate_share"),
        "legacy_missing_panel_meta": not has_meta,
    }

def preload_close_panel(
    *,
    start: date,
    end: date,
    universe: str = "CSI300",
) -> dict[str, dict[str, float]]:
    """date → {sym → close} via qlib $close."""
    from server.plugins.qlib_bridge import query_dataset_features

    _ensure_tools()
    load_start = (start - timedelta(days=IC_WINDOW_DAYS * 2 + 30)).isoformat()
    load_end = (end + timedelta(days=15)).isoformat()
    tr = query_dataset_features(
        instruments=universe.lower() if universe else "csi300",
        fields=["$close"],
        start=load_start,
        end=load_end,
    )
    panel = list((tr.data or {}).get("panel") or [])
    logger.info("replay: close panel rows=%s dates=%s", len(panel), len(_panel_to_close_cs(panel)))
    return _panel_to_close_cs(panel)


def next_day_returns(
    closes: dict[str, dict[str, float]],
    t: date,
    t1: date,
) -> dict[str, float]:
    """sym → close[t1]/close[t]-1 for intersection."""
    c0 = closes.get(t.isoformat()) or {}
    c1 = closes.get(t1.isoformat()) or {}
    out: dict[str, float] = {}
    for sym, p0 in c0.items():
        p1 = c1.get(sym)
        if p0 and p1 and p0 > 0:
            out[sym] = p1 / p0 - 1.0
    return out


def hs300_ret_from_closes(
    closes: dict[str, dict[str, float]],
    t: date,
    t1: date,
) -> float | None:
    """Try index codes inside close panel; else None (caller may fall back to PG)."""
    for code in ("000300", "SH000300", "399300", "sh000300"):
        # Index may not be in stock universe — check normalized
        pass
    # CSI300 constituents panel usually lacks index itself
    return None


def hs300_ret_pg(t: date, t1: date) -> float | None:
    from server.storage.db_sync import sync_session

    with sync_session() as db:
        for sym in ("000300", "SH000300", "399300"):
            r0 = (
                db.execute(
                    select(StockDaily)
                    .where(
                        StockDaily.symbol == sym,
                        StockDaily.trade_date <= t,
                        StockDaily.close.is_not(None),
                    )
                    .order_by(StockDaily.trade_date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            r1 = (
                db.execute(
                    select(StockDaily)
                    .where(
                        StockDaily.symbol == sym,
                        StockDaily.trade_date <= t1,
                        StockDaily.close.is_not(None),
                    )
                    .order_by(StockDaily.trade_date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if r0 and r1 and r0.close and r1.close and float(r0.close) > 0:
                return float(r1.close) / float(r0.close) - 1.0
    return None


def daily_factor_ic(
    factor_cs: dict[str, dict[str, float]],
    closes: dict[str, dict[str, float]],
    day: date,
    next_day: date,
) -> float | None:
    """Cross-sectional Pearson IC of factor(day) vs ret(day→next_day)."""
    raw = factor_cs.get(day.isoformat()) or {}
    rets = next_day_returns(closes, day, next_day)
    xs: list[float] = []
    ys: list[float] = []
    for sym, fv in raw.items():
        if sym in rets:
            xs.append(float(fv))
            ys.append(float(rets[sym]))
    if len(xs) < 5:
        return None
    if np.std(xs) < 1e-12 or np.std(ys) < 1e-12:
        return None
    return float(np.corrcoef(xs, ys)[0, 1])


def reweight_factors(
    *,
    as_of: date,
    prev_td: date,
    calendar: list[date],
    factor_meta: list[dict[str, Any]],
    panels: dict[str, dict[str, dict[str, float]]],
    closes: dict[str, dict[str, float]],
    window: int = IC_WINDOW_DAYS,
) -> tuple[dict[str, float], dict[str, float], dict[str, bool], list[str], date]:
    """Compute |ICIR|-normalized weights with greedy prune. Returns
    (weights, ic_map, flip_map, kept_ids, window_end).
    """
    # Window end = previous trading day; assert anti-lookahead
    assert_eval_window_safe(as_of=as_of, window_end=prev_td, prev_trading=prev_td)

    # Collect up to ``window`` trading days ending at prev_td
    eligible = [d for d in calendar if d <= prev_td]
    if len(eligible) < 5:
        # Allow calendar before start: build from closes keys
        eligible = sorted(
            date.fromisoformat(k) for k in closes if date.fromisoformat(k) <= prev_td
        )
    win_days = eligible[-window:]
    if not win_days:
        raise LookaheadBiasError(f"empty IC window for as_of={as_of}")
    window_end = win_days[-1]
    assert_eval_window_safe(as_of=as_of, window_end=window_end, prev_trading=prev_td)

    icirs: dict[str, float] = {}
    ics: dict[str, float] = {}
    flips: dict[str, bool] = {}
    cal_idx = {d: i for i, d in enumerate(sorted(set(eligible)))}
    sorted_cal = sorted(cal_idx)

    def _next_after(d: date) -> date | None:
        # Prefer calendar successor
        for x in sorted_cal:
            if x > d:
                return x
        return next_trading_day(d)

    for f in factor_meta:
        fid = f["id"]
        pcs = panels.get(fid) or {}
        series: list[float] = []
        for d in win_days:
            nd = _next_after(d)
            if nd is None or nd > prev_td:
                # Forward return day may be as_of itself when d=prev_td:
                # label uses close[t+1]/close[t]; for d=prev_td, t+1 can be as_of —
                # that uses as_of close which is known at end of as_of, but at
                # reweight time (end of as_of / prediction) we MUST NOT use as_of
                # returns for weight estimation. Cap: next day must be ≤ prev_td
                # for the *return realization*? 
                # Spec: window uses t-1 and before. Factor at day d, return d→d+1.
                # For d = prev_td = t-1, return is (t-1)→t which uses close[t]=as_of —
                # THAT IS LOOKAHEAD for weights decided at as_of before close? 
                # Live job runs after close of t, so close[t] is known.
                # Walk-forward at end of day t: knowing close[t] is OK for evaluating
                # prediction made at t, but weights for scoring at t should only use
                # info ≤ t-1. So IC for day d=t-1 needs ret (t-1)→t = uses close[t].
                # Strict PIT at *open* of t would exclude that; at *close* of t (job
                # cadence) include it. Spec says "t-1 日及之前" for the rolling window
                # dates, and max date ≤ t-1. The return label for day t-1 naturally
                # involves day t close — industry practice for EOD signals.
                # We allow nd == as_of for the last window day only.
                if nd is None:
                    continue
                if nd > as_of:
                    continue
            ic = daily_factor_ic(pcs, closes, d, nd)
            if ic is not None and ic == ic:
                series.append(ic)
        if len(series) < 5:
            continue
        mean = sum(series) / len(series)
        var = sum((x - mean) ** 2 for x in series) / len(series)
        std = math.sqrt(var) or 1e-9
        ics[fid] = mean
        icirs[fid] = mean / std
        flips[fid] = mean < 0

    weights_raw = normalize_abs_icir_weights(icirs)
    if not weights_raw:
        return {}, {}, {}, [], window_end

    # Build z-sections at prev_td for corr prune
    factor_zs: dict[str, dict[str, float]] = {}
    for fid in weights_raw:
        raw = (panels.get(fid) or {}).get(prev_td.isoformat()) or {}
        z = winsorize_zscore(raw)
        if z is not None and len(z) >= 10:
            factor_zs[fid] = z
    kept = drop_redundant_factors(factor_zs, weights_raw, threshold=CORR_DROP_THRESHOLD)
    # Re-normalize after prune
    pruned = {fid: weights_raw[fid] for fid in kept if fid in weights_raw}
    weights = normalize_abs_icir_weights(pruned) if pruned else {}
    return weights, ics, flips, list(weights.keys()), window_end


def score_universe(
    *,
    as_of: date,
    factor_meta: list[dict[str, Any]],
    panels: dict[str, dict[str, dict[str, float]]],
    weights: dict[str, float],
    flips: dict[str, bool],
    kept: list[str],
) -> dict[str, float]:
    meta_by = {f["id"]: f for f in factor_meta}
    factor_zs: dict[str, dict[str, float]] = {}
    for fid in kept:
        raw = (panels.get(fid) or {}).get(as_of.isoformat()) or {}
        z = winsorize_zscore(raw)
        if z is not None and len(z) >= 5:
            factor_zs[fid] = z
    if not factor_zs:
        return {}
    # If kept empty of z, fall back to all weighted
    use = [fid for fid in kept if fid in factor_zs] or list(factor_zs.keys())
    all_syms: set[str] = set()
    for fid in use:
        all_syms |= set(factor_zs[fid])
    scores: dict[str, float] = {}
    for sym in all_syms:
        total = 0.0
        n = 0
        for fid in use:
            zmap = factor_zs.get(fid) or {}
            if sym not in zmap:
                continue
            z = zmap[sym]
            if not math.isfinite(z):
                continue
            signed = -z if flips.get(fid) else z
            c = float(weights.get(fid, 0.0)) * signed
            if not math.isfinite(c):
                continue
            total += c
            n += 1
        if n:
            scores[sym] = total
    return scores


def score_universe_with_contribs(
    *,
    as_of: date,
    factor_meta: list[dict[str, Any]],
    panels: dict[str, dict[str, dict[str, float]]],
    weights: dict[str, float],
    flips: dict[str, bool],
    kept: list[str],
) -> dict[str, dict[str, Any]]:
    """Per-symbol composite score plus top factor contributions."""
    meta_by = {f["id"]: f for f in factor_meta}
    factor_zs: dict[str, dict[str, float]] = {}
    for fid in kept:
        raw = (panels.get(fid) or {}).get(as_of.isoformat()) or {}
        z = winsorize_zscore(raw)
        if z is not None and len(z) >= 5:
            factor_zs[fid] = z
    if not factor_zs:
        return {}
    use = [fid for fid in kept if fid in factor_zs] or list(factor_zs.keys())
    all_syms: set[str] = set()
    for fid in use:
        all_syms |= set(factor_zs[fid])
    out: dict[str, dict[str, Any]] = {}
    for sym in all_syms:
        contribs: list[dict[str, Any]] = []
        total = 0.0
        for fid in use:
            zmap = factor_zs.get(fid) or {}
            if sym not in zmap:
                continue
            z = zmap[sym]
            if not math.isfinite(z):
                continue
            signed = -z if flips.get(fid) else z
            c = float(weights.get(fid, 0.0)) * signed
            if not math.isfinite(c):
                continue
            total += c
            fm = meta_by.get(fid) or {}
            contribs.append(
                {
                    "name": fm.get("name") or fid,
                    "contribution": round(c, 6),
                    "z": round(signed, 6),
                }
            )
        if contribs:
            contribs.sort(key=lambda x: abs(float(x["contribution"])), reverse=True)
            out[sym] = {"score": total, "contribs": contribs[:3]}
    return out


def summarize_daily(rows: list[dict[str, Any]], *, exclude_agent_fallback: bool = False) -> dict[str, Any]:
    usable = rows
    if exclude_agent_fallback:
        usable = [r for r in rows if not (r.get("meta") or {}).get("agent_fallback")]
    ics = [float(r["ic"]) for r in usable if r.get("ic") is not None]
    mean_ic = sum(ics) / len(ics) if ics else None
    if ics and len(ics) >= 2:
        mu = mean_ic or 0.0
        var = sum((x - mu) ** 2 for x in ics) / len(ics)
        std = math.sqrt(var) or 1e-9
        icir = mu / std
    else:
        icir = None
    cum_excess = 0.0
    n_ex = 0
    for r in usable:
        if r.get("top20_ret") is not None and r.get("bench_ret") is not None:
            cum_excess += float(r["top20_ret"]) - float(r["bench_ret"])
            n_ex += 1
    hits = [float(r["hit"]) for r in usable if r.get("hit") is not None]
    return {
        "n_days": len(usable),
        "mean_ic": round(mean_ic, 6) if mean_ic is not None else None,
        "icir": round(icir, 6) if icir is not None else None,
        "cum_excess": round(cum_excess, 6) if n_ex else None,
        "mean_hit": round(sum(hits) / len(hits), 4) if hits else None,
        "mean_top20_ret": round(
            sum(float(r["top20_ret"]) for r in usable if r.get("top20_ret") is not None)
            / max(1, sum(1 for r in usable if r.get("top20_ret") is not None)),
            6,
        )
        if any(r.get("top20_ret") is not None for r in usable)
        else None,
    }


def run_replay(
    *,
    start: date,
    end: date,
    reweight_every: int = DEFAULT_REWEIGHT_EVERY,
    top_n: int = TOP_LONG,
    universe: str = "CSI300",
    exclude_families: list[str] | None = None,
    ab_label: str | None = None,
    ab_group_id: str | None = None,
    persist: bool = True,
    factor_limit: int = DEFAULT_FACTOR_LIMIT,
    ignore_created_at: bool = False,
    replay_mode: str | None = None,
) -> dict[str, Any]:
    """Execute walk-forward replay; optionally persist run + daily rows."""
    if end < start:
        raise ValueError("end < start")

    mode = resolve_replay_mode(replay_mode=replay_mode, ignore_created_at=ignore_created_at)

    _ensure_tools()

    # Warm calendar covering IC window
    cal_start = start - timedelta(days=IC_WINDOW_DAYS * 2 + 40)
    calendar = trading_days_between(cal_start, end + timedelta(days=15))
    trade_days = [d for d in calendar if start <= d <= end]
    if not trade_days:
        raise RuntimeError(f"no trading days in [{start}, {end}]")

    all_factors = load_factor_pool(
        end,
        exclude_families=exclude_families,
        limit=factor_limit,
        replay_mode=mode,
    )
    if not all_factors:
        raise RuntimeError("no factors in pool for replay range")

    eval_index = load_eval_asof_index([str(f["id"]) for f in all_factors])

    panels, panel_meta = preload_factor_panels(all_factors, start=start, end=end, universe=universe)
    closes = preload_close_panel(start=start, end=end, universe=universe)

    factor_ids = [str(f["id"]) for f in all_factors]
    with_panel_ids = [fid for fid, p in panels.items() if p]
    frozen_weights: dict[str, float] = {}
    frozen_flips: dict[str, bool] = {}
    frozen_kept: list[str] = []
    days_since_reweight = reweight_every  # force first day

    daily_rows: list[dict[str, Any]] = []
    factors_available_series: list[dict[str, Any]] = []
    for t in trade_days:
        prev_td = prev_trading_day(calendar, t)
        if prev_td is None:
            continue

        factors_t = filter_factors_for_day(
            all_factors,
            t=t,
            prev_td=prev_td,
            replay_mode=mode,
            eval_index=eval_index,
        )
        factors_available_series.append(
            {"trade_date": t.isoformat(), "n": len(factors_t)}
        )
        if not factors_t:
            continue

        need_reweight = days_since_reweight >= reweight_every or not frozen_weights
        if need_reweight:
            weight_source = "fallback_icir"
            try:
                from server.research.factor_weights import load_learned_weights_as_of_sync

                learned = load_learned_weights_as_of_sync(
                    [str(f["id"]) for f in factors_t],
                    as_of=t,
                )
            except Exception:  # noqa: BLE001
                learned = {}
            if learned:
                # Prefer point-in-time FactorWeight snapshots; keep flips from IC window when possible
                try:
                    _w, ics, flips, _kept, win_end = reweight_factors(
                        as_of=t,
                        prev_td=prev_td,
                        calendar=calendar,
                        factor_meta=factors_t,
                        panels=panels,
                        closes=closes,
                        window=IC_WINDOW_DAYS,
                    )
                except LookaheadBiasError:
                    raise
                except Exception:  # noqa: BLE001
                    ics, flips, win_end = {}, {}, prev_td
                w = {}
                for f in factors_t:
                    fid = str(f["id"])
                    lw = learned.get(fid)
                    if lw is not None and float(lw.get("final_weight") or 0) > 1e-12:
                        w[fid] = float(lw["final_weight"])
                        flips.setdefault(fid, bool(float(f.get("ic") or 0) < 0))
                # normalize
                s = sum(abs(v) for v in w.values()) or 1.0
                w = {k: abs(v) / s for k, v in w.items()}
                kept = list(w.keys())
                weight_source = "learned"
                if not w:
                    weight_source = "fallback_icir"
                    try:
                        w, ics, flips, kept, win_end = reweight_factors(
                            as_of=t,
                            prev_td=prev_td,
                            calendar=calendar,
                            factor_meta=factors_t,
                            panels=panels,
                            closes=closes,
                            window=IC_WINDOW_DAYS,
                        )
                    except LookaheadBiasError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("reweight fail %s: %s", t, exc)
                        w, flips, kept, win_end = {}, {}, [], prev_td
            else:
                try:
                    w, ics, flips, kept, win_end = reweight_factors(
                        as_of=t,
                        prev_td=prev_td,
                        calendar=calendar,
                        factor_meta=factors_t,
                        panels=panels,
                        closes=closes,
                        window=IC_WINDOW_DAYS,
                    )
                except LookaheadBiasError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("reweight fail %s: %s", t, exc)
                    w, flips, kept, win_end = {}, {}, [], prev_td
            if w:
                frozen_weights, frozen_flips, frozen_kept = w, flips, kept
                days_since_reweight = 0
                reweight_meta = {
                    "reweighted": True,
                    "window_end": win_end.isoformat() if hasattr(win_end, "isoformat") else str(win_end),
                    "n_factors": len(kept),
                    "weights": {k: round(v, 6) for k, v in frozen_weights.items()},
                    "kept_factor_ids": list(kept),
                    "weight_source": weight_source,
                }
            else:
                reweight_meta = {
                    "reweighted": False,
                    "reason": "empty_weights",
                    "weight_source": weight_source,
                }
        else:
            reweight_meta = {"reweighted": False}
            # Drop factors no longer eligible
            frozen_kept = [fid for fid in frozen_kept if any(f["id"] == fid for f in factors_t)]
            frozen_weights = {k: v for k, v in frozen_weights.items() if k in frozen_kept}

        days_since_reweight += 1
        if not frozen_weights:
            continue

        scores = score_universe(
            as_of=t,
            factor_meta=factors_t,
            panels=panels,
            weights=frozen_weights,
            flips=frozen_flips,
            kept=frozen_kept,
        )
        if len(scores) < top_n:
            continue

        t1 = next_trading_day(t)
        rets = next_day_returns(closes, t, t1)
        # Align IC: all scored names with returns
        sc_list: list[float] = []
        rt_list: list[float] = []
        for sym, sc in scores.items():
            if sym in rets:
                sc_list.append(sc)
                rt_list.append(rets[sym])
        ic = spearman_ic(sc_list, rt_list)

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        top = [s for s, _ in ranked[:top_n]]
        top_rets = [rets[s] for s in top if s in rets]
        top20_ret = (sum(top_rets) / len(top_rets)) if top_rets else None
        hit = (
            sum(1 for r in top_rets if r > 0) / len(top_rets) if top_rets else None
        )
        bench = hs300_ret_from_closes(closes, t, t1)
        if bench is None:
            bench = hs300_ret_pg(t, t1)

        daily_rows.append(
            {
                "trade_date": t.isoformat(),
                "ic": round(ic, 6) if ic is not None else None,
                "top20_ret": round(top20_ret, 6) if top20_ret is not None else None,
                "bench_ret": round(bench, 6) if bench is not None else None,
                "hit": round(hit, 4) if hit is not None else None,
                "meta": {
                    **reweight_meta,
                    "target_date": t1.isoformat(),
                    "n_scored": len(scores),
                    "n_top_with_ret": len(top_rets),
                    "factors_available_n": len(factors_t),
                },
            }
        )

    summary = summarize_daily(daily_rows)
    if panel_meta.get("cf_estimate_share") is not None:
        summary["cf_estimate_share"] = panel_meta.get("cf_estimate_share")
    params = {
        "reweight_every": reweight_every,
        "top_n": top_n,
        "universe": universe,
        "exclude_families": exclude_families or [],
        "ic_window": IC_WINDOW_DAYS,
        "corr_threshold": CORR_DROP_THRESHOLD,
        "factor_limit": factor_limit,
        "replay_mode": mode,
        "ignore_created_at": mode == "research",
        "factor_ids": factor_ids,
        "factor_ids_with_panel": with_panel_ids,
        "family_distribution": _family_distribution(all_factors),
        "family_distribution_with_panel": _family_distribution(all_factors, with_panel_ids),
        "cf_estimate_share": panel_meta.get("cf_estimate_share"),
        "cf_factor_ids": (panel_meta.get("cf") or {}).get("cf_factor_ids") or [],
        "skipped_alt_non_cf": panel_meta.get("skipped_alt_non_cf", 0),
        "factors_available_n_series": factors_available_series,
        "factors_available_n_mean": round(
            sum(x["n"] for x in factors_available_series) / max(1, len(factors_available_series)),
            2,
        )
        if factors_available_series
        else 0,
    }
    if mode == "research":
        params["contamination_risk"] = True
    elif mode == "apriori":
        params["selection_bias_note"] = APRIORI_SELECTION_BIAS_NOTE
    run_id = uuid4().hex
    result = {
        "id": run_id,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "params": params,
        "ab_label": ab_label,
        "ab_group_id": ab_group_id,
        "summary": summary,
        "status": "done",
        "daily": daily_rows,
        "n_daily": len(daily_rows),
        "contamination_risk": mode == "research",
        "replay_mode": mode,
        "selection_bias_note": params.get("selection_bias_note"),
    }
    if persist:
        persist_replay_result(result)
    return result


def persist_replay_result(result: dict[str, Any]) -> str:
    from server.storage.db_sync import sync_session

    run_id = str(result["id"])
    with sync_session() as db:
        db.add(
            PredictionReplayRun(
                id=run_id,
                start_date=result["start_date"],
                end_date=result["end_date"],
                params=dict(result.get("params") or {}),
                ab_label=result.get("ab_label"),
                ab_group_id=result.get("ab_group_id"),
                summary=dict(result.get("summary") or {}),
                status=str(result.get("status") or "done"),
            )
        )
        db.flush()  # ensure parent exists before daily FK inserts
        for row in result.get("daily") or []:
            db.add(
                PredictionReplayDaily(
                    id=uuid4().hex,
                    run_id=run_id,
                    trade_date=row["trade_date"],
                    ic=row.get("ic"),
                    top20_ret=row.get("top20_ret"),
                    bench_ret=row.get("bench_ret"),
                    hit=row.get("hit"),
                    meta=dict(row.get("meta") or {}),
                )
            )
        db.commit()
    return run_id


def run_ab_replay(
    *,
    start: date,
    end: date,
    reweight_every: int = DEFAULT_REWEIGHT_EVERY,
    **kwargs: Any,
) -> dict[str, Any]:
    """Two runs: exclude capital_flow families vs full factor set."""
    group = uuid4().hex
    full = run_replay(
        start=start,
        end=end,
        reweight_every=reweight_every,
        exclude_families=None,
        ab_label="full",
        ab_group_id=group,
        **kwargs,
    )
    no_cf = run_replay(
        start=start,
        end=end,
        reweight_every=reweight_every,
        exclude_families=["capital_flow"],
        ab_label="no_capital_flow",
        ab_group_id=group,
        **kwargs,
    )
    s_full = full.get("summary") or {}
    s_ncf = no_cf.get("summary") or {}

    def _delta(a: Any, b: Any) -> float | None:
        if a is None or b is None:
            return None
        return round(float(a) - float(b), 6)

    compare = {
        "ab_group_id": group,
        "full_run_id": full["id"],
        "no_capital_flow_run_id": no_cf["id"],
        "mean_ic_full": s_full.get("mean_ic"),
        "mean_ic_no_cf": s_ncf.get("mean_ic"),
        "mean_ic_delta_full_minus_nocf": _delta(s_full.get("mean_ic"), s_ncf.get("mean_ic")),
        "icir_full": s_full.get("icir"),
        "icir_no_cf": s_ncf.get("icir"),
        "icir_delta": _delta(s_full.get("icir"), s_ncf.get("icir")),
        "cum_excess_full": s_full.get("cum_excess"),
        "cum_excess_no_cf": s_ncf.get("cum_excess"),
        "cum_excess_delta": _delta(s_full.get("cum_excess"), s_ncf.get("cum_excess")),
        "note": "正 delta 表示纳入资金流因子后指标更高",
        "factor_diff": _ab_factor_compare(full.get("params") or {}, no_cf.get("params") or {}),
    }
    return {"full": full, "no_capital_flow": no_cf, "compare": compare}


# ---- query helpers for API ----

async def list_replay_runs(*, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    from sqlalchemy import func

    factory = get_session_factory()
    lim = min(max(int(limit or 20), 1), 200)
    off = max(int(offset or 0), 0)
    async with factory() as db:
        total = int(
            (
                await db.execute(select(func.count()).select_from(PredictionReplayRun))
            ).scalar()
            or 0
        )
        rows = (
            await db.execute(
                select(PredictionReplayRun)
                .order_by(PredictionReplayRun.created_at.desc())
                .offset(off)
                .limit(lim)
            )
        ).scalars().all()
        return {
            "items": [_run_dict(r) for r in rows],
            "count": len(rows),
            "total": total,
            "limit": lim,
            "offset": off,
        }


async def get_replay_run(run_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        run = await db.get(PredictionReplayRun, run_id)
        if run is None:
            return None
        daily = (
            await db.execute(
                select(PredictionReplayDaily)
                .where(PredictionReplayDaily.run_id == run_id)
                .order_by(PredictionReplayDaily.trade_date.asc())
            )
        ).scalars().all()
        out = _run_dict(run)
        out["daily"] = [_daily_dict(d) for d in daily]
        return out


async def delete_replay_run(run_id: str) -> dict[str, Any] | None:
    """Delete run (+ cascaded daily). Clear ab_group_id on remaining sibling."""
    factory = get_session_factory()
    async with factory() as db:
        run = await db.get(PredictionReplayRun, run_id)
        if run is None:
            return None
        group = run.ab_group_id
        await db.delete(run)
        cleared = 0
        if group:
            siblings = (
                await db.execute(
                    select(PredictionReplayRun).where(
                        PredictionReplayRun.ab_group_id == group,
                        PredictionReplayRun.id != run_id,
                    )
                )
            ).scalars().all()
            for s in siblings:
                s.ab_group_id = None
                cleared += 1
        await db.commit()
        return {"ok": True, "deleted": run_id, "cleared_ab_group": cleared, "ab_group_id": group}


async def compare_ab_group(ab_group_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(PredictionReplayRun).where(PredictionReplayRun.ab_group_id == ab_group_id)
            )
        ).scalars().all()
    if len(rows) < 2:
        return None
    by_label = {r.ab_label or r.id: r for r in rows}
    if "factor_only" in by_label and "agent" in by_label:
        factor_run = by_label["factor_only"]
        agent_run = by_label["agent"]
        factor_d = await get_replay_run(factor_run.id)
        agent_d = await get_replay_run(agent_run.id)
        sf = (factor_run.summary or {}) if factor_run else {}
        sa = (agent_run.summary or {}) if agent_run else {}

        def _delta(a: Any, b: Any) -> float | None:
            if a is None or b is None:
                return None
            return round(float(b) - float(a), 6)

        compare: dict[str, Any] = {
            "ab_mode": "agent",
            "mean_ic_delta": _delta(sf.get("mean_ic"), sa.get("mean_ic")),
            "icir_delta": _delta(sf.get("icir"), sa.get("icir")),
            "cum_excess_delta": _delta(sf.get("cum_excess"), sa.get("cum_excess")),
            "mean_ic_factor": sf.get("mean_ic"),
            "mean_ic_agent": sa.get("mean_ic"),
            "icir_factor": sf.get("icir"),
            "icir_agent": sa.get("icir"),
            "cum_excess_factor": sf.get("cum_excess"),
            "cum_excess_agent": sa.get("cum_excess"),
            "fallback_days": sa.get("fallback_days"),
            "context_coverage_mean": sa.get("context_coverage_mean"),
            "note": "正 delta 表示 Agent 判断优于纯因子",
            "invalid": False,
        }
        return {
            "ab_group_id": ab_group_id,
            "factor_only": factor_d,
            "agent": agent_d,
            "full": factor_d,
            "no_capital_flow": agent_d,
            "compare": compare,
        }

    full = by_label.get("full")
    ncf = by_label.get("no_capital_flow")
    if not full or not ncf:
        # pick any two
        full, ncf = rows[0], rows[1]
    full_d = await get_replay_run(full.id)
    ncf_d = await get_replay_run(ncf.id)
    sf, sn = (full.summary or {}), (ncf.summary or {})
    fp = (full.params or {}) if full else {}
    np_ = (ncf.params or {}) if ncf else {}

    def _delta(a: Any, b: Any) -> float | None:
        if a is None or b is None:
            return None
        return round(float(a) - float(b), 6)

    factor_diff = _ab_factor_compare(fp, np_)
    compare: dict[str, Any] = {
        "mean_ic_delta_full_minus_nocf": _delta(sf.get("mean_ic"), sn.get("mean_ic")),
        "icir_delta": _delta(sf.get("icir"), sn.get("icir")),
        "cum_excess_delta": _delta(sf.get("cum_excess"), sn.get("cum_excess")),
        "mean_ic_full": sf.get("mean_ic"),
        "mean_ic_no_cf": sn.get("mean_ic"),
        "icir_full": sf.get("icir"),
        "icir_no_cf": sn.get("icir"),
        "cum_excess_full": sf.get("cum_excess"),
        "cum_excess_no_cf": sn.get("cum_excess"),
        "factor_diff": factor_diff,
        "invalid": bool(factor_diff.get("invalid")),
        "invalid_message": factor_diff.get("message"),
    }
    if factor_diff.get("invalid"):
        # Do not present deltas as a valid "no difference" conclusion
        compare["note"] = factor_diff.get("message")
        compare["mean_ic_delta_full_minus_nocf"] = None
        compare["icir_delta"] = None
        compare["cum_excess_delta"] = None
    else:
        compare["note"] = "正 delta 表示纳入资金流因子后指标更高"

    return {
        "ab_group_id": ab_group_id,
        "full": full_d,
        "no_capital_flow": ncf_d,
        "compare": compare,
    }


def _contamination_risk(params: dict[str, Any] | None) -> bool:
    p = params or {}
    if p.get("replay_mode") == "research":
        return True
    return bool(p.get("contamination_risk") or p.get("ignore_created_at"))


def _selection_bias_note(params: dict[str, Any] | None) -> str | None:
    p = params or {}
    if p.get("replay_mode") == "apriori":
        return str(p.get("selection_bias_note") or APRIORI_SELECTION_BIAS_NOTE)
    return None


def _run_dict(r: PredictionReplayRun) -> dict[str, Any]:
    params = r.params or {}
    return {
        "id": r.id,
        "start_date": r.start_date,
        "end_date": r.end_date,
        "params": params,
        "ab_label": r.ab_label,
        "ab_group_id": r.ab_group_id,
        "summary": r.summary or {},
        "status": r.status,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "contamination_risk": _contamination_risk(params),
        "replay_mode": params.get("replay_mode") or ("research" if params.get("ignore_created_at") else "pit"),
        "selection_bias_note": _selection_bias_note(params),
    }


def _daily_dict(d: PredictionReplayDaily) -> dict[str, Any]:
    return {
        "trade_date": d.trade_date,
        "ic": d.ic,
        "top20_ret": d.top20_ret,
        "bench_ret": d.bench_ret,
        "hit": d.hit,
        "meta": d.meta or {},
    }
