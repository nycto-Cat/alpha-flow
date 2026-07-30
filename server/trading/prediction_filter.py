"""Prediction track-record driven market filter for signal replay."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select

from server.research.composite import PRED_KIND
from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard
from server.trading.regime_filter import evaluate_regime_filter, normalize_market_filter


def _to_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


async def _load_prediction_cards_before(as_of: date, *, limit: int = 5000) -> list[AnalysisCard]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(limit)
            )
        ).scalars().all()
    out: list[AnalysisCard] = []
    for r in rows:
        meta = r.meta or {}
        if meta.get("kind") != PRED_KIND:
            continue
        pd = _to_date(meta.get("prediction_date"))
        if pd is None or pd >= as_of:
            continue
        out.append(r)
    return out


def _trading_days_before(trade_date: date, calendar: list[date], n: int) -> list[date]:
    prior = [d for d in calendar if d < trade_date]
    return prior[-n:] if prior else []


def _aggregate_day_stats(
    cards: list[AnalysisCard],
    pool_symbols: set[str],
) -> dict[str, Any]:
    reviewed = [
        c
        for c in cards
        if isinstance(c.review_result, dict) and c.review_result.get("hit") in (True, False)
    ]
    hits = sum(1 for c in reviewed if c.review_result.get("hit") is True)  # type: ignore[union-attr]
    hit_rate = (hits / len(reviewed)) if reviewed else None

    scoped = [c for c in cards if (c.symbol or "") in pool_symbols] if pool_symbols else cards
    longs = [c for c in scoped if (c.meta or {}).get("side") == "long"]
    bull_ratio = (len(longs) / len(scoped)) if scoped else None
    return {
        "sample_n": len(reviewed),
        "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
        "bull_ratio": round(bull_ratio, 4) if bull_ratio is not None else None,
        "prediction_n": len(scoped),
    }


async def evaluate_prediction_filter(
    trade_date: date,
    calendar: list[date],
    pool_symbols: list[str],
    index_closes_by_date: dict[str, float],
    *,
    lookback_days: int = 5,
    hit_threshold: float = 0.55,
    min_samples: int = 10,
    bull_threshold: float = 0.6,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Return (blocks_new_entries, warning, meta) for prediction_driven mode."""
    lookback = max(1, int(lookback_days))
    pool_set = {str(s) for s in pool_symbols if s}
    window_days = _trading_days_before(trade_date, calendar, lookback)

    cards = await _load_prediction_cards_before(trade_date)
    by_day: dict[str, list[AnalysisCard]] = {}
    for c in cards:
        pd = str((c.meta or {}).get("prediction_date") or "")[:10]
        if pd:
            by_day.setdefault(pd, []).append(c)

    window_stats: list[dict[str, Any]] = []
    total_reviewed = 0
    total_hits = 0
    latest_bull: float | None = None
    latest_day: str | None = None

    for d in window_days:
        key = d.isoformat()
        group = by_day.get(key) or []
        st = _aggregate_day_stats(group, pool_set)
        st["prediction_date"] = key
        window_stats.append(st)
        if st["sample_n"]:
            total_reviewed += int(st["sample_n"])
            total_hits += int(round(float(st["hit_rate"] or 0) * int(st["sample_n"])))

    overall_hit = (total_hits / total_reviewed) if total_reviewed > 0 else None

    for d in reversed(window_days):
        key = d.isoformat()
        group = by_day.get(key) or []
        if group:
            st = _aggregate_day_stats(group, pool_set)
            if st["bull_ratio"] is not None:
                latest_bull = float(st["bull_ratio"])
                latest_day = key
                break

    meta: dict[str, Any] = {
        "market_filter": "prediction_driven",
        "prediction_lookback_days": lookback,
        "prediction_hit_threshold": float(hit_threshold),
        "prediction_min_samples": int(min_samples),
        "prediction_bull_threshold": float(bull_threshold),
        "prediction_sample_n": total_reviewed,
        "prediction_hit_rate": round(overall_hit, 4) if overall_hit is not None else None,
        "prediction_bull_ratio": latest_bull,
        "prediction_latest_date": latest_day,
        "prediction_window": window_stats,
    }

    if total_reviewed < int(min_samples):
        meta["prediction_fallback"] = "index_ma20"
        meta["prediction_fallback_reason"] = f"samples {total_reviewed} < min {min_samples}"
        blocked, warning, fb_meta = evaluate_regime_filter("index_ma20", trade_date, index_closes_by_date)
        meta.update({f"fallback_{k}": v for k, v in fb_meta.items()})
        meta["regime_blocked"] = blocked
        return blocked, warning, meta

    if overall_hit is None or overall_hit < float(hit_threshold):
        meta["regime_blocked"] = True
        meta["blocked_by_prediction"] = True
        meta["prediction_block_reason"] = "hit_rate_below_threshold"
        return (
            True,
            f"prediction hit_rate {overall_hit} < {hit_threshold}",
            meta,
        )

    if latest_bull is None:
        meta["regime_blocked"] = True
        meta["blocked_by_prediction"] = True
        meta["prediction_block_reason"] = "no_bull_ratio"
        return True, "no prediction bull ratio for latest window day", meta

    blocked = latest_bull < float(bull_threshold)
    meta["regime_blocked"] = blocked
    if blocked:
        meta["blocked_by_prediction"] = True
        meta["prediction_block_reason"] = "bull_ratio_below_threshold"
    return blocked, None, meta


async def evaluate_market_filter(
    market_filter: str,
    trade_date: date,
    calendar: list[date],
    index_closes_by_date: dict[str, float],
    pool_symbols: list[str],
    *,
    prediction_lookback_days: int = 5,
    prediction_hit_threshold: float = 0.55,
    prediction_min_samples: int = 10,
    prediction_bull_threshold: float = 0.6,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Unified market filter dispatch."""
    mf = normalize_market_filter(market_filter)
    if mf == "prediction_driven":
        return await evaluate_prediction_filter(
            trade_date,
            calendar,
            pool_symbols,
            index_closes_by_date,
            lookback_days=prediction_lookback_days,
            hit_threshold=prediction_hit_threshold,
            min_samples=prediction_min_samples,
            bull_threshold=prediction_bull_threshold,
        )
    return evaluate_regime_filter(mf, trade_date, index_closes_by_date)
