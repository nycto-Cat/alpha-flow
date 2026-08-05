"""Composite factor scoring for T+1 prediction.

Pipeline:
  valid factors → drop corr>0.7 redundancy → per-factor cross-section
  winsorize(3σ) + z-score → ICIR-weighted sum (flip if IC<0) → rank.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import numpy as np
from sqlalchemy import delete, select

from server.plugins.qlib_bridge import (
    calendar_coverage,
    ensure_qlib_init,
    expected_qlib_coverage_date,
    prediction_stale_reason,
    resolve_prediction_score_day,
)

logger = logging.getLogger(__name__)

CORR_DROP_THRESHOLD = 0.7
WINSOR_SIGMA = 3.0
ICIR_LOOKBACK_HINT = 60  # documented window; weights from latest FactorEvaluation
TOP_LONG = 20
TOP_SHORT = 10
PRED_KIND = "t1_prediction"


def prediction_confidence(
    *,
    score: float,
    rank: int,
    book_size: int,
    mean_abs_icir: float | None = None,
) -> tuple[float, str]:
    """Synthesize T+1 card confidence in [0.35, 0.90] with a human-readable note.

    Prior formula ``min(0.85, 0.5 + |score|*0.05)`` saturated at 0.85 for almost
    every composite book member (weighted z-sums routinely exceed ~7).
    """
    abs_s = abs(float(score))
    # Soft saturation: |s|≈1 → ~0.12, |s|≈3 → ~0.23, asymptote 0.25
    score_part = 0.25 * math.tanh(abs_s / 1.5)
    n = max(int(book_size), 1)
    r = max(1, min(int(rank), n))
    rank_part = 0.22 * (1.0 - (r - 1) / n)
    icir = max(0.0, float(mean_abs_icir or 0.0))
    icir_part = min(0.12, icir * 0.08)
    base = 0.38
    conf = round(min(0.90, max(0.35, base + score_part + rank_part + icir_part)), 2)
    note = (
        f"T+1合成：基线 {base:.2f} + 综合分 {score_part:.2f}(|s|={abs_s:.2f}) "
        f"+ 排名 {rank_part:.2f}(#{r}/{n}) + |ICIR| {icir_part:.2f}({icir:.2f})；"
        f"封顶 0.90"
    )
    return conf, note


def _to_a_code(instrument: str) -> str:
    """Normalize qlib/prefixed codes to 6-digit A-share code."""
    s = str(instrument or "").strip().upper()
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s.replace("SH", "").replace("SZ", "").replace("BJ", "")


def enrich_prediction_market_fields(
    symbols: list[str],
    *,
    as_of: date | None = None,
) -> dict[str, dict[str, Any]]:
    """Batch attach name / industry / last / mcap / pe / pb / MA5 for prediction rows.

    Returns ``{symbol: fields, ..., \"_coverage\": {...}}``. Missing values are null
    (never fabricated). Industry falls back to ``industry_map`` when snapshot empty.
    """
    from sqlalchemy import select

    from server.market.industry_map import load_industry_map
    from server.storage.db_sync import sync_session
    from server.storage.models import StockDaily, StockSnapshot

    track_fields = ("name", "industry", "latest_close", "total_market_cap", "pe")

    def _opt_float(v: Any) -> float | None:
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _opt_str(v: Any) -> str | None:
        if v is None:
            return None
        s = str(v).strip()
        if not s or s in ("None", "nan", "-"):
            return None
        return s

    codes = [_to_a_code(s) for s in symbols if _to_a_code(s)]
    codes = list(dict.fromkeys(c for c in codes if re.fullmatch(r"\d{6}", c)))
    if not codes:
        return {
            "_coverage": {
                "name_n": 0,
                "industry_n": 0,
                "close_n": 0,
                "mcap_n": 0,
                "pe_n": 0,
                "total": 0,
            }
        }
    ref = as_of or date.today()
    out: dict[str, dict[str, Any]] = {c: {} for c in codes}

    with sync_session() as db:
        snap_rows = (
            db.execute(select(StockSnapshot).where(StockSnapshot.symbol.in_(codes))).scalars().all()
        )
        for r in snap_rows:
            code = str(r.symbol)
            bucket = out.setdefault(code, {})
            nm = _opt_str(getattr(r, "name", None))
            if nm:
                bucket["name"] = nm
            ind = _opt_str(getattr(r, "industry", None))
            if ind:
                bucket["industry"] = ind
            if r.latest is not None:
                close = round(float(r.latest), 4)
                bucket["last"] = close
                bucket["latest_close"] = close
            tmc = _opt_float(getattr(r, "total_market_cap", None))
            if tmc is not None:
                bucket["total_market_cap"] = tmc
            cmc = _opt_float(getattr(r, "circ_market_cap", None))
            if cmc is not None:
                bucket["circ_market_cap"] = cmc
            pe_v = _opt_float(getattr(r, "pe", None))
            if pe_v is not None:
                bucket["pe"] = pe_v
            pb_v = _opt_float(getattr(r, "pb", None))
            if pb_v is not None:
                bucket["pb"] = pb_v
            bucket["snapshot_time"] = (
                r.snapshot_time.isoformat() if r.snapshot_time else None
            )

        for code in codes:
            closes = (
                db.execute(
                    select(StockDaily.close)
                    .where(
                        StockDaily.symbol == code,
                        StockDaily.trade_date <= ref,
                        StockDaily.close.is_not(None),
                    )
                    .order_by(StockDaily.trade_date.desc())
                    .limit(5)
                )
            ).scalars().all()
            vals = [float(x) for x in closes if x is not None]
            if vals:
                pit_close = round(vals[0], 4)
                out[code]["support_ma5"] = round(sum(vals) / len(vals), 4)
                out[code]["close_trade_date"] = ref.isoformat()
                # Historical as_of: prefer PIT daily close over live snapshot
                if as_of is not None:
                    out[code]["last"] = pit_close
                    out[code]["latest_close"] = pit_close
                elif out[code].get("last") is None:
                    out[code]["last"] = pit_close
                    out[code]["latest_close"] = pit_close
            bucket = out.setdefault(code, {})
            bucket.setdefault("name", None)
            bucket.setdefault("industry", None)
            bucket.setdefault("latest_close", bucket.get("last"))
            bucket.setdefault("total_market_cap", None)
            bucket.setdefault("circ_market_cap", None)
            bucket.setdefault("pe", None)
            bucket.setdefault("pb", None)
            bucket.setdefault("snapshot_time", None)

    # Fill names missing from snapshots via registry (optional; never block enrich)
    missing = [c for c in codes if not (out.get(c) or {}).get("name")]
    if missing:
        try:
            from server.market import instrument_registry as ireg

            for c in missing:
                nm = ireg.stock_name(c)
                if nm:
                    out.setdefault(c, {})["name"] = str(nm).strip()
        except Exception as exc:  # noqa: BLE001
            logger.info("prediction name registry soft-fail: %s", exc)

    # Industry fallback via industry_map (null if still missing — never invent)
    try:
        imap = load_industry_map()
    except Exception:  # noqa: BLE001
        imap = {}
    for code in codes:
        bucket = out.setdefault(code, {})
        if not bucket.get("industry"):
            mapped = imap.get(code) if imap else None
            if mapped:
                bucket["industry"] = str(mapped).strip()
            else:
                bucket["industry"] = None

    for code in codes:
        bucket = out[code]
        missing_list = [k for k in track_fields if bucket.get(k) is None]
        bucket["fields_missing"] = missing_list

    coverage = {
        "name_n": sum(1 for c in codes if out[c].get("name")),
        "industry_n": sum(1 for c in codes if out[c].get("industry")),
        "close_n": sum(1 for c in codes if out[c].get("latest_close") is not None),
        "mcap_n": sum(1 for c in codes if out[c].get("total_market_cap") is not None),
        "pe_n": sum(1 for c in codes if out[c].get("pe") is not None),
        "total": len(codes),
    }
    out["_coverage"] = coverage  # type: ignore[assignment]
    return out


def _attach_market_fields(items: list[dict[str, Any]], market: dict[str, dict[str, Any]]) -> None:
    for it in items:
        code = _to_a_code(str(it.get("symbol") or ""))
        if code:
            it["symbol"] = code
        m = market.get(code) or {}
        # Always expose snapshot-joined fields (null when missing)
        it["name"] = m.get("name")
        it["industry"] = m.get("industry")
        it["latest_close"] = m.get("latest_close") if m.get("latest_close") is not None else m.get("last")
        it["snapshot_time"] = m.get("snapshot_time")
        it["total_market_cap"] = m.get("total_market_cap")
        it["market_cap"] = m.get("total_market_cap")
        it["circ_market_cap"] = m.get("circ_market_cap")
        it["pe"] = m.get("pe")
        it["pb"] = m.get("pb")
        it["fields_missing"] = list(m.get("fields_missing") or [])
        if m.get("last") is not None:
            it["last"] = m["last"]
        if m.get("support_ma5") is not None:
            it["support_ma5"] = m["support_ma5"]


def winsorize_zscore(
    raw: dict[str, float],
    *,
    sigma: float = WINSOR_SIGMA,
) -> dict[str, float] | None:
    """Cross-section winsorize at ±sigma·std then z-score.

    Returns ``None`` when the cross-section is invalid (empty, std=0, or non-finite output).
    """
    if not raw:
        return None
    clean: dict[str, float] = {}
    for sym, val in raw.items():
        try:
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            clean[sym] = fv
    if len(clean) < 3:
        return None
    syms = list(clean.keys())
    arr = np.array([clean[s] for s in syms], dtype=float)
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=0))
    if sd < 1e-12:
        return None
    lo, hi = mu - sigma * sd, mu + sigma * sd
    clipped = np.clip(arr, lo, hi)
    mu2 = float(np.mean(clipped))
    sd2 = float(np.std(clipped, ddof=0))
    if sd2 < 1e-12:
        return None
    out: dict[str, float] = {}
    for i, s in enumerate(syms):
        z = float((clipped[i] - mu2) / sd2)
        if math.isfinite(z):
            out[s] = z
    if len(out) < 3:
        return None
    return out


def _pearson(a: dict[str, float], b: dict[str, float]) -> float:
    keys = sorted(set(a) & set(b))
    if len(keys) < 5:
        return 0.0
    xa = np.array([a[k] for k in keys], dtype=float)
    xb = np.array([b[k] for k in keys], dtype=float)
    if np.nanstd(xa) < 1e-12 or np.nanstd(xb) < 1e-12:
        return 0.0
    return float(np.corrcoef(xa, xb)[0, 1])


def drop_redundant_factors(
    factor_zs: dict[str, dict[str, float]],
    weights: dict[str, float],
    *,
    threshold: float = CORR_DROP_THRESHOLD,
) -> list[str]:
    """Greedy keep: sort by |weight| desc, drop if |corr| with kept > threshold."""
    ordered = sorted(factor_zs.keys(), key=lambda fid: abs(weights.get(fid, 0.0)), reverse=True)
    kept: list[str] = []
    for fid in ordered:
        z = factor_zs[fid]
        redundant = False
        for k in kept:
            if abs(_pearson(z, factor_zs[k])) > threshold:
                redundant = True
                break
        if not redundant:
            kept.append(fid)
    return kept


def compute_composite_scores(
    factor_zs: dict[str, dict[str, float]],
    kept: list[str],
    weights: dict[str, float],
    meta_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, float], dict[str, list[dict[str, Any]]], dict[str, int]]:
    """Sum ICIR-weighted z contributions; skip non-finite z/contrib per symbol."""
    all_syms: set[str] = set()
    for fid in kept:
        all_syms |= set(factor_zs[fid])
    scores: dict[str, float] = {}
    contrib_map: dict[str, list[dict[str, Any]]] = {}
    nan_factor_skips: dict[str, int] = {}
    for sym in all_syms:
        parts: list[dict[str, Any]] = []
        total = 0.0
        for fid in kept:
            zmap = factor_zs[fid]
            if sym not in zmap:
                continue
            meta = meta_by_id[fid]
            z = zmap[sym]
            if not math.isfinite(z):
                fname = str(meta.get("name") or fid)
                nan_factor_skips[fname] = nan_factor_skips.get(fname, 0) + 1
                continue
            signed_z = -z if meta["flip"] else z
            w = weights[fid]
            c = w * signed_z
            if not math.isfinite(c):
                fname = str(meta.get("name") or fid)
                nan_factor_skips[fname] = nan_factor_skips.get(fname, 0) + 1
                continue
            total += c
            parts.append(
                {
                    "factor_id": fid,
                    "name": meta["name"],
                    "weight": round(w, 6),
                    "weight_source": meta.get("weight_source") or "fallback_icir",
                    "ic": meta["ic"],
                    "icir": meta["icir"],
                    "z": round(z, 6),
                    "contrib": round(c, 6),
                    "flipped": bool(meta["flip"]),
                }
            )
        if not parts:
            continue
        if not math.isfinite(total):
            continue
        parts.sort(key=lambda x: abs(x["contrib"]), reverse=True)
        scores[sym] = total
        contrib_map[sym] = parts[:3]
    return scores, contrib_map, nan_factor_skips


def _load_valid_factors_sync(
    *,
    limit: int = 30,
    as_of: date | datetime | None = None,
) -> list[dict[str, Any]]:
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings
    from server.research.factor_weights import load_learned_weights_as_of_sync
    from server.storage.models import Factor, FactorEvaluation

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url:
        return []
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    out: list[dict[str, Any]] = []
    try:
        with Session() as db:
            rows = (
                db.execute(
                    select(Factor)
                    .where(Factor.status == "valid")
                    .order_by(Factor.updated_at.desc())
                    .limit(max(1, min(limit, 50)))
                )
            ).scalars().all()
            fids = [f.id for f in rows if f.formula]
            learned = load_learned_weights_as_of_sync(fids, as_of=as_of) if fids else {}
            for f in rows:
                if not f.formula:
                    continue
                ev = (
                    db.execute(
                        select(FactorEvaluation)
                        .where(FactorEvaluation.factor_id == f.id)
                        .order_by(FactorEvaluation.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                ic = float(ev.ic) if ev and ev.ic is not None else 0.0
                icir = float(ev.icir) if ev and ev.icir is not None else 0.0
                lw = learned.get(f.id)
                if lw is not None and float(lw.get("final_weight") or 0) > 1e-12:
                    weight = float(lw["final_weight"])
                    weight_source = "learned"
                else:
                    weight = abs(icir) if abs(icir) > 1e-9 else 0.0
                    weight_source = "fallback_icir"
                out.append(
                    {
                        "id": f.id,
                        "name": f.name,
                        "formula": f.formula,
                        "universe": f.universe or "CSI300",
                        "ic": ic,
                        "icir": icir,
                        "weight": weight,
                        "weight_source": weight_source,
                        "flip": ic < 0,
                        "evaluation_id": (str(ev.id)[:12] if ev and ev.id else None),
                    }
                )
    finally:
        engine.dispose()
    return out


def _factor_cross_section(formula: str, universe: str, as_of: date, *, factor_id: str | None = None) -> dict[str, float]:
    """Single-factor cross-section for as_of (DB cache → preload batch path)."""
    from server.research.factor_cross_section import load_factor_cross_sections_for_day

    if not factor_id:
        factor_id = "unknown"
    factors = [{"id": factor_id, "formula": formula, "name": "x", "universe": universe}]
    batch = load_factor_cross_sections_for_day(
        factors, trade_date=as_of, universe=universe, prefer_db=True, write_through=False
    )
    return batch.get(factor_id, {})


def assert_qlib_fresh_for_prediction(
    *,
    as_of: date | None = None,
    now: datetime | None = None,
) -> tuple[bool, str, date | None]:
    """Require qlib calendar last >= score_day (calendar-resolved when as_of omitted)."""
    ok, msg = ensure_qlib_init()
    if not ok:
        return False, f"qlib 未初始化：{msg}", None
    first, last = calendar_coverage()
    target = as_of if as_of is not None else resolve_prediction_score_day(now=now)
    if last is None:
        return False, "Qlib 日历缺失，无法生成 T+1 预测", None
    if last < target:
        return (
            False,
            prediction_stale_reason(score_day=target, cov_last=last, now=now),
            last,
        )
    return True, "ok", last


def preview_next_prediction_session(*, now: datetime | None = None) -> dict[str, Any]:
    """Preview score_day → target_date and whether qlib data is ready."""
    score_day = resolve_prediction_score_day(now=now)
    target = next_trading_day(score_day)
    fresh, reason, cov_last = assert_qlib_fresh_for_prediction(as_of=score_day, now=now)
    return {
        "score_day": score_day.isoformat(),
        "target_date": target.isoformat(),
        "data_ready": fresh,
        "reason": None if fresh else reason,
        "coverage_last": cov_last.isoformat() if cov_last else None,
    }


def next_trading_day(after: date) -> date:
    """Next weekday after `after` that appears in qlib calendar, else +1 business day."""
    _ok, _msg = ensure_qlib_init()
    first, last = calendar_coverage()
    try:
        from qlib.data import D

        cal = list(D.calendar(start_time=(after - timedelta(days=5)).isoformat(), end_time=(after + timedelta(days=20)).isoformat()))
        days = [pd_ts.date() if hasattr(pd_ts, "date") else date.fromisoformat(str(pd_ts)[:10]) for pd_ts in cal]
        for d in days:
            if d > after:
                return d
    except Exception as exc:  # noqa: BLE001
        logger.info("calendar next-day soft-fail: %s", exc)
    # Fallback: skip weekends
    d = after + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    if last and d > last + timedelta(days=5):
        return after + timedelta(days=1)
    return d


def build_composite_day_context(
    *,
    score_day: date,
    universe: str = "CSI300",
    as_of: date | datetime | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """Load valid factors, cross-section z maps, and kept set for one score day."""
    weight_as_of = as_of if as_of is not None else score_day
    factors = _load_valid_factors_sync(limit=limit, as_of=weight_as_of)
    if not factors:
        return {
            "ok": False,
            "reason": "无 status=valid 因子，无法复合打分",
            "score_day": score_day,
            "factors": [],
            "meta_by_id": {},
            "factor_zs": {},
            "weights": {},
            "kept": [],
        }

    factors = [f for f in factors if f["weight"] > 1e-9]
    if not factors:
        return {
            "ok": False,
            "reason": "有效因子 ICIR 均为 0",
            "score_day": score_day,
            "factors": [],
            "meta_by_id": {},
            "factor_zs": {},
            "weights": {},
            "kept": [],
        }

    factor_zs: dict[str, dict[str, float]] = {}
    meta_by_id = {f["id"]: f for f in factors}
    uni = universe or "CSI300"
    from server.research.factor_cross_section import (
        MIN_CROSS_SECTION_SYMBOLS,
        load_factor_cross_sections_for_day,
    )

    raw_by_id = load_factor_cross_sections_for_day(
        factors, trade_date=score_day, universe=uni, prefer_db=True, write_through=False
    )

    max_raw_syms = 0
    for f in factors:
        raw = raw_by_id.get(f["id"]) or {}
        max_raw_syms = max(max_raw_syms, len(raw))
        z = winsorize_zscore(raw)
        if z is None or len(z) < MIN_CROSS_SECTION_SYMBOLS:
            logger.warning(
                "因子 %s 当日截面无效（std=0/全空/标的<%s），已剔除",
                f.get("name") or f["id"],
                MIN_CROSS_SECTION_SYMBOLS,
            )
            continue
        factor_zs[f["id"]] = z

    if not factor_zs:
        reason = "所有有效因子当日截面为空"
        if max_raw_syms < MIN_CROSS_SECTION_SYMBOLS:
            reason += (
                f"（最大截面仅 {max_raw_syms} 只，需≥{MIN_CROSS_SECTION_SYMBOLS}；"
                "多为 Qlib 未就绪时的 stub 回填，请确认 QLIB_DATA_DIR 为 Linux 路径并运行 "
                "scripts/qlib_data_build.py --full，再 scripts/backfill_factor_cross_section.py --reset-checkpoint）"
            )
        return {
            "ok": False,
            "reason": reason,
            "score_day": score_day,
            "factors": factors,
            "meta_by_id": meta_by_id,
            "factor_zs": {},
            "weights": {},
            "kept": [],
        }

    weights = {fid: float(meta_by_id[fid]["weight"]) for fid in factor_zs}
    kept = drop_redundant_factors(factor_zs, weights, threshold=CORR_DROP_THRESHOLD)
    return {
        "ok": True,
        "reason": None,
        "score_day": score_day,
        "factors": factors,
        "meta_by_id": meta_by_id,
        "factor_zs": factor_zs,
        "weights": weights,
        "kept": kept,
    }


def rank_by_composite(
    *,
    date_s: str | None = None,
    top_n: int = TOP_LONG,
    bottom_n: int = TOP_SHORT,
    universe: str = "CSI300",
    as_of: date | datetime | None = None,
) -> dict[str, Any]:
    """Compute composite scores and return top_n / bottom_n with factor contributions."""
    if as_of is not None:
        if isinstance(as_of, datetime):
            score_day = as_of.date()
        else:
            score_day = as_of
    else:
        score_day = date.fromisoformat(date_s[:10]) if date_s else resolve_prediction_score_day()
    weight_as_of = as_of if as_of is not None else score_day

    from server.config import get_settings
    from server.research.prediction_regime import prediction_regime_asof

    regime, regime_meta = prediction_regime_asof(score_day)
    settings = get_settings()
    if regime == "bear":
        eff_top_n = max(1, min(int(settings.pred_short_regime_long_n), 50))
        eff_bottom_n = max(1, min(int(settings.pred_short_regime_short_n), 50))
    else:
        eff_top_n = max(1, min(int(top_n), 50))
        eff_bottom_n = max(1, min(int(bottom_n), 50))

    fresh, reason, cov_last = assert_qlib_fresh_for_prediction(as_of=score_day)
    if not fresh:
        return {
            "ok": False,
            "skipped": True,
            "reason": reason,
            "date": score_day.isoformat(),
            "coverage_last": cov_last.isoformat() if cov_last else None,
            "long": [],
            "short": [],
        }

    ctx = build_composite_day_context(
        score_day=score_day,
        universe=universe,
        as_of=weight_as_of,
        limit=30,
    )
    if not ctx["ok"]:
        return {
            "ok": False,
            "skipped": True,
            "reason": ctx["reason"],
            "date": score_day.isoformat(),
            "long": [],
            "short": [],
        }

    factor_zs = ctx["factor_zs"]
    meta_by_id = ctx["meta_by_id"]
    kept = ctx["kept"]
    weights = ctx["weights"]
    dropped = [fid for fid in factor_zs if fid not in kept]

    scores, contrib_map, nan_factor_skips = compute_composite_scores(
        factor_zs, kept, weights, meta_by_id
    )

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    long_n = eff_top_n
    short_n = eff_bottom_n
    long_items = []
    for i, (sym, sc) in enumerate(ranked[:long_n], 1):
        long_items.append(
            {
                "symbol": sym,
                "score": round(sc, 6),
                "rank": i,
                "side": "long",
                "view": "看多",
                "contributions": contrib_map.get(sym) or [],
            }
        )
    short_items = []
    for i, (sym, sc) in enumerate(reversed(ranked[-short_n:]), 1):
        short_items.append(
            {
                "symbol": sym,
                "score": round(sc, 6),
                "rank": i,
                "side": "short",
                "view": "看空",
                "contributions": contrib_map.get(sym) or [],
            }
        )

    market = enrich_prediction_market_fields(
        [it["symbol"] for it in long_items + short_items],
        as_of=score_day,
    )
    coverage = market.get("_coverage") if isinstance(market.get("_coverage"), dict) else None
    _attach_market_fields(long_items, market)
    _attach_market_fields(short_items, market)

    mean_icir = float(np.mean([abs(meta_by_id[f]["icir"]) for f in kept])) if kept else 0.0
    target = next_trading_day(score_day)
    n_learned = sum(1 for fid in kept if meta_by_id[fid].get("weight_source") == "learned")
    return {
        "ok": True,
        "date": score_day.isoformat(),
        "target_date": target.isoformat(),
        "coverage_last": cov_last.isoformat() if cov_last else None,
        "universe": universe,
        "universe_size": len({sym for fid in kept for sym in factor_zs[fid]}),
        "factors_used": [
            {
                "id": fid,
                "name": meta_by_id[fid]["name"],
                "ic": meta_by_id[fid]["ic"],
                "icir": meta_by_id[fid]["icir"],
                "weight": weights[fid],
                "weight_source": meta_by_id[fid].get("weight_source") or "fallback_icir",
                "flip": meta_by_id[fid]["flip"],
                "evaluation_id": meta_by_id[fid].get("evaluation_id"),
            }
            for fid in kept
        ],
        "factors_dropped": dropped,
        "mean_abs_icir": round(mean_icir, 6),
        "weight_source": "learned" if n_learned else "fallback_icir",
        "regime": regime,
        "regime_meta": regime_meta,
        "long_n": long_n,
        "short_n": short_n,
        "long": long_items,
        "short": short_items,
        "icir_lookback_hint": ICIR_LOOKBACK_HINT,
        "factors_dropped_corr": dropped,
        "skipped": False,
        "coverage": coverage,
        "nan_factor_skips": {k: v for k, v in nan_factor_skips.items() if v > 0},
    }


def format_prediction_table(result: dict[str, Any]) -> str:
    if result.get("skipped") or not result.get("ok"):
        return f"【明日预测清单】已跳过：{result.get('reason') or '未知原因'}"
    lines = [
        f"【明日预测清单】预测日 {result.get('date')} → 目标交易日 {result.get('target_date')}",
        f"复合因子数 {len(result.get('factors_used') or [])}（剔除相关>{CORR_DROP_THRESHOLD} 冗余 "
        f"{len(result.get('factors_dropped_corr') or [])} 个），"
        f"平均|ICIR|={result.get('mean_abs_icir')}",
        "",
        "看多 Top20：",
        "  方向 | 代码 | 名称 | 现价 | 5日支撑 | 分数 | 主要贡献因子",
    ]
    for it in result.get("long") or []:
        tops = "、".join(
            f"{c['name']}({c['contrib']:+.2f})" for c in (it.get("contributions") or [])[:3]
        )
        name = it.get("name") or "—"
        last = it.get("last")
        ma5 = it.get("support_ma5")
        last_s = f"{last:.2f}" if isinstance(last, (int, float)) else "—"
        ma5_s = f"{ma5:.2f}" if isinstance(ma5, (int, float)) else "—"
        lines.append(
            f"  看多 | {it['symbol']} | {name} | {last_s} | {ma5_s} | "
            f"{it['score']:+.3f} | {tops or '—'}"
        )
    lines.append("")
    lines.append("看空 Bottom10：")
    lines.append("  方向 | 代码 | 名称 | 现价 | 5日支撑 | 分数 | 主要贡献因子")
    for it in result.get("short") or []:
        tops = "、".join(
            f"{c['name']}({c['contrib']:+.2f})" for c in (it.get("contributions") or [])[:3]
        )
        name = it.get("name") or "—"
        last = it.get("last")
        ma5 = it.get("support_ma5")
        last_s = f"{last:.2f}" if isinstance(last, (int, float)) else "—"
        ma5_s = f"{ma5:.2f}" if isinstance(ma5, (int, float)) else "—"
        lines.append(
            f"  看空 | {it['symbol']} | {name} | {last_s} | {ma5_s} | "
            f"{it['score']:+.3f} | {tops or '—'}"
        )
    lines.append("")
    lines.append("模型预测仅供参考，不构成投资建议。")
    return "\n".join(lines)


async def persist_prediction_cards(result: dict[str, Any]) -> dict[str, Any]:
    """Write long/short prediction AnalysisCards (expires = target day end).

    Re-running for the same prediction_date replaces prior t1_prediction cards
    so the scoreboard does not accumulate duplicates.
    """
    from server.memory.cards import save_card
    from server.storage.db import get_session_factory
    from server.storage.models import AnalysisCard

    if not result.get("ok") or result.get("skipped"):
        return {"saved": 0, "ids": [], "replaced": 0}
    pred_date = result["date"]
    target = result["target_date"]
    # expires at end of target trading day (UTC+8 approx as 15:30 CN → store as target 16:00 UTC+8)
    expires = datetime.fromisoformat(f"{target}T16:00:00+08:00")

    replaced = 0
    factory = get_session_factory()
    async with factory() as db:
        # JSONB contains: same prediction_date batch (kind + date)
        day = str(pred_date)[:10]
        try:
            res = await db.execute(
                delete(AnalysisCard).where(
                    AnalysisCard.meta.contains({"kind": PRED_KIND, "prediction_date": day})
                )
            )
            replaced = int(res.rowcount or 0)
            await db.commit()
        except Exception:  # noqa: BLE001
            await db.rollback()
            rows = (
                await db.execute(
                    select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(2000)
                )
            ).scalars().all()
            for r in rows:
                meta = r.meta or {}
                if meta.get("kind") != PRED_KIND:
                    continue
                if str(meta.get("prediction_date") or "")[:10] != day:
                    continue
                await db.delete(r)
                replaced += 1
            await db.commit()

    long_items = list(result.get("long") or [])
    short_items = list(result.get("short") or [])
    mean_icir = result.get("mean_abs_icir")
    ids: list[str] = []
    for it in long_items + short_items:
        contribs = it.get("contributions") or []
        side = str(it.get("side") or "")
        book_size = len(long_items) if side == "long" else len(short_items)
        conf, conf_note = prediction_confidence(
            score=float(it["score"]),
            rank=int(it.get("rank") or 1),
            book_size=book_size or 1,
            mean_abs_icir=float(mean_icir) if mean_icir is not None else None,
        )
        evidence = [
            (
                f"[plugin.factor_toolkit.rank_by_composite, {pred_date}] "
                f"composite_score={it['score']} side={it['side']} rank={it['rank']}"
            ),
            (
                f"[plugin.factor_toolkit.rank_by_composite, {pred_date}] "
                f"目标日 {target}（T+1），贡献Top3："
                + "；".join(f"{c['name']} w={c['weight']} z={c['z']} c={c['contrib']}" for c in contribs)
            ),
            (
                f"[plugin.factor_toolkit.rank_by_composite, {pred_date}] "
                f"历史平均|ICIR|={mean_icir}；置信度={conf}（{conf_note}）；模型预测仅供参考"
            ),
        ]
        code = _to_a_code(str(it.get("symbol") or ""))
        name = it.get("name")
        card = await save_card(
            {
                "id": uuid4().hex,
                "symbol": code or it["symbol"],
                "title": f"T+1预测 {it['view']} {name or code or it['symbol']} @{pred_date}",
                "view": it["view"],
                "evidence": evidence,
                "confidence": conf,
                "created_by": "quant_researcher",
                "expires_at": expires.isoformat(),
                "meta": {
                    "kind": PRED_KIND,
                    "horizon": 1,
                    "side": it["side"],
                    "score": it["score"],
                    "rank": it["rank"],
                    "book_size": book_size,
                    "prediction_date": pred_date,
                    "target_date": target,
                    "contributions": contribs,
                    "mean_abs_icir": mean_icir,
                    "name": name,
                    "last": it.get("last"),
                    "support_ma5": it.get("support_ma5"),
                    "confidence_note": conf_note,
                },
            }
        )
        ids.append(card["id"])
    from server.research.agent_predictions import persist_agent_predictions

    agent_saved = await persist_agent_predictions(result)
    return {"saved": len(ids), "ids": ids, "replaced": replaced, "agent_predictions": agent_saved}


def spearman_ic(scores: list[float], rets: list[float]) -> float | None:
    if len(scores) < 5 or len(scores) != len(rets):
        return None
    try:
        from scipy.stats import spearmanr  # type: ignore

        corr, _ = spearmanr(scores, rets)
        if corr != corr:
            return None
        return float(corr)
    except Exception:
        # Manual rank Pearson
        def _rank(xs: list[float]) -> np.ndarray:
            order = np.argsort(xs)
            ranks = np.empty(len(xs), dtype=float)
            ranks[order] = np.arange(1, len(xs) + 1, dtype=float)
            return ranks

        ra, rb = _rank(scores), _rank(rets)
        if np.std(ra) < 1e-12 or np.std(rb) < 1e-12:
            return None
        return float(np.corrcoef(ra, rb)[0, 1])
