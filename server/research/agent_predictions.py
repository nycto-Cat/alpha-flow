"""Agent prediction persistence, daily query, and settlement."""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError

from server.memory import card_review as rev
from server.research.composite import PRED_KIND, _to_a_code, next_trading_day, prediction_confidence
from server.research.pit_snapshot import price_at_predict_pit, support_5d_pit
from server.research.settlement_coverage import stock_daily_coverage
from server.storage.db import get_session_factory
from server.storage.models import AgentPrediction, StockDaily

logger = logging.getLogger(__name__)

PRED_SOURCE = "composite"


def _is_finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def top_factors_from_contribs(contribs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    def _contrib_abs(c: dict[str, Any]) -> float:
        raw = c.get("contrib") if c.get("contrib") is not None else c.get("contribution")
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return -1.0
        return abs(val) if math.isfinite(val) else -1.0

    ranked = sorted(contribs or [], key=_contrib_abs, reverse=True)
    out: list[dict[str, Any]] = []
    for c in ranked:
        if len(out) >= 3:
            break
        z = c.get("z")
        contrib = c.get("contrib") if c.get("contrib") is not None else c.get("contribution")
        if not _is_finite_number(z) or not _is_finite_number(contrib):
            continue
        out.append(
            {
                "name": str(c.get("name") or ""),
                "value": float(z),
                "contribution": float(contrib),
            }
        )
    return out


def sanitize_top_factors(stored: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Filter non-finite entries from persisted top_factors JSONB."""
    out: list[dict[str, Any]] = []
    for item in stored or []:
        value = item.get("value")
        contrib = item.get("contribution")
        if not _is_finite_number(value) or not _is_finite_number(contrib):
            continue
        out.append(
            {
                "name": str(item.get("name") or ""),
                "value": float(value),
                "contribution": float(contrib),
            }
        )
    return out[:3]


def _build_rationale(it: dict[str, Any], *, pred_date: str, target: str, mean_icir: Any) -> str:
    contribs = it.get("contributions") or []
    tops = "；".join(
        f"{c.get('name')} w={c.get('weight')} z={c.get('z')} c={c.get('contrib')}" for c in contribs[:3]
    )
    return (
        f"T+1 composite @{pred_date} → {target} "
        f"score={it.get('score')} rank={it.get('rank')} side={it.get('side')}; "
        f"Top3: {tops or '—'}; |ICIR|={mean_icir}"
    )


async def persist_agent_predictions(result: dict[str, Any]) -> dict[str, Any]:
    """Upsert PIT snapshot rows from rank_by_composite output."""
    if not result.get("ok") or result.get("skipped"):
        return {"saved": 0, "upserted": 0}

    pred_date = date.fromisoformat(str(result["date"])[:10])
    target_s = str(result.get("target_date") or "")
    target_d = date.fromisoformat(target_s[:10]) if target_s else next_trading_day(pred_date)
    mean_icir = result.get("mean_abs_icir")
    regime = str(result.get("regime") or "bull")
    long_items = list(result.get("long") or [])
    short_items = list(result.get("short") or [])

    rows: list[dict[str, Any]] = []
    for it in long_items + short_items:
        code = _to_a_code(str(it.get("symbol") or ""))
        if not code:
            continue
        side = str(it.get("side") or "long")
        book_size = len(long_items) if side == "long" else len(short_items)
        conf, conf_note = prediction_confidence(
            score=float(it["score"]),
            rank=int(it.get("rank") or 1),
            book_size=book_size or 1,
            mean_abs_icir=float(mean_icir) if mean_icir is not None else None,
        )
        px, px_meta = price_at_predict_pit(code, pred_date)
        sup, sup_meta = support_5d_pit(code, pred_date)
        snap_meta = {
            "kind": PRED_KIND,
            **px_meta,
            **sup_meta,
            "confidence_note": conf_note,
            "mean_abs_icir": float(mean_icir) if mean_icir is not None else None,
        }
        rows.append(
            {
                "id": uuid4().hex,
                "predict_date": pred_date,
                "target_date": target_d,
                "symbol": code,
                "name": it.get("name"),
                "direction": side,
                "regime": regime,
                "horizon": 1,
                "source": PRED_SOURCE,
                "confidence": conf,
                "rationale": _build_rationale(it, pred_date=pred_date.isoformat(), target=target_s, mean_icir=mean_icir),
                "rank": int(it.get("rank") or 0) or None,
                "price_at_predict": px,
                "support_5d": sup,
                "score": float(it["score"]),
                "top_factors": top_factors_from_contribs(it.get("contributions")),
                "meta": snap_meta,
            }
        )

    if not rows:
        return {"saved": 0, "upserted": 0}

    factory = get_session_factory()
    upserted = 0
    async with factory() as db:
        for row in rows:
            existing = (
                await db.execute(
                    select(AgentPrediction).where(
                        AgentPrediction.predict_date == row["predict_date"],
                        AgentPrediction.symbol == row["symbol"],
                        AgentPrediction.horizon == row["horizon"],
                        AgentPrediction.source == row["source"],
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(AgentPrediction(**row))
                upserted += 1
            else:
                changed = False
                if existing.name is None and row.get("name"):
                    existing.name = row["name"]
                    changed = True
                if existing.price_at_predict is None and row.get("price_at_predict") is not None:
                    existing.price_at_predict = row["price_at_predict"]
                    changed = True
                if existing.support_5d is None and row.get("support_5d") is not None:
                    existing.support_5d = row["support_5d"]
                    changed = True
                if existing.score is None and row.get("score") is not None:
                    existing.score = row["score"]
                    changed = True
                if not existing.top_factors and row.get("top_factors"):
                    existing.top_factors = row["top_factors"]
                    changed = True
                if existing.confidence is None and row.get("confidence") is not None:
                    existing.confidence = row["confidence"]
                    changed = True
                if existing.rationale is None and row.get("rationale"):
                    existing.rationale = row["rationale"]
                    changed = True
                if existing.regime is None and row.get("regime"):
                    existing.regime = row["regime"]
                    changed = True
                meta = dict(existing.meta or {})
                for k, v in (row.get("meta") or {}).items():
                    if k not in meta or meta.get(k) is None:
                        meta[k] = v
                        changed = True
                if changed:
                    existing.meta = meta
                    upserted += 1
        await db.commit()

    return {"saved": len(rows), "upserted": upserted}


async def _eod_close_exact(db: Any, symbol: str, trade_date: date) -> tuple[date | None, float | None]:
    row = (
        await db.execute(
            select(StockDaily)
            .where(
                StockDaily.symbol == symbol,
                StockDaily.trade_date == trade_date,
                StockDaily.close.is_not(None),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.close is None:
        return None, None
    return row.trade_date, float(row.close)


async def _eod_close_fallback(
    db: Any,
    symbol: str,
    on_or_before: date,
    *,
    after_date: date,
) -> tuple[date | None, float | None]:
    """Suspended stock: nearest close on or before target, strictly after predict_date."""
    row = (
        await db.execute(
            select(StockDaily)
            .where(
                StockDaily.symbol == symbol,
                StockDaily.trade_date <= on_or_before,
                StockDaily.trade_date > after_date,
                StockDaily.close.is_not(None),
            )
            .order_by(StockDaily.trade_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.close is None:
        return None, None
    return row.trade_date, float(row.close)


async def _resolve_settle_price(
    db: Any,
    symbol: str,
    target_date: date,
    predict_date: date,
    *,
    archive_ok: bool,
) -> tuple[date | None, float | None, str | None]:
    """Return (price_date, price, settle_fallback_date_iso)."""
    if not archive_ok:
        return None, None, None
    px_date, px = await _eod_close_exact(db, symbol, target_date)
    if px is not None and px > 0:
        return px_date, px, None
    fb_date, fb_px = await _eod_close_fallback(db, symbol, target_date, after_date=predict_date)
    if fb_px is not None and fb_px > 0 and fb_date is not None:
        return fb_date, fb_px, fb_date.isoformat()
    return None, None, None


async def _eod_close(db: Any, symbol: str, on_or_before: date) -> tuple[date | None, float | None]:
    """Legacy helper — exact day or last close on/before (tests)."""
    px_date, px = await _eod_close_exact(db, symbol, on_or_before)
    if px is not None:
        return px_date, px
    row = (
        await db.execute(
            select(StockDaily)
            .where(
                StockDaily.symbol == symbol,
                StockDaily.trade_date <= on_or_before,
                StockDaily.close.is_not(None),
            )
            .order_by(StockDaily.trade_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.close is None:
        return None, None
    return row.trade_date, float(row.close)


async def _settle_row(
    db: Any,
    row: AgentPrediction,
    *,
    as_of: date,
    deferred_dates: dict[str, str],
    coverage_cache: dict[str, dict[str, Any]],
) -> bool:
    changed = False
    baseline = row.price_at_predict
    if baseline is None or baseline <= 0:
        return False
    view = _view_for_direction(str(row.direction or "long"))
    pred_d = row.predict_date
    meta = dict(row.meta or {})

    async def _archive_ok(d: date) -> bool:
        key = d.isoformat()
        if key in deferred_dates:
            return False
        if key not in coverage_cache:
            coverage_cache[key] = await stock_daily_coverage(db, d)
        cov = coverage_cache[key]
        if not cov.get("ok"):
            deferred_dates[key] = "deferred_archive_pending"
            return False
        return True

    t1_date = row.target_date or next_trading_day(pred_d)
    if row.ret_t1 is None and t1_date <= as_of:
        archive_ok = await _archive_ok(t1_date)
        px_date, rp, fb_iso = await _resolve_settle_price(
            db, row.symbol, t1_date, pred_d, archive_ok=archive_ok
        )
        if rp is not None and rp > 0:
            ret = (rp - baseline) / baseline
            _, hit, _ = rev.judge_t1_direction(view, ret)
            row.ret_t1 = round(ret, 6)
            row.hit_t1 = hit
            if fb_iso:
                meta["settle_fallback_date_t1"] = fb_iso
                meta["settle_price_date_t1"] = fb_iso
            elif px_date:
                meta["settle_price_date_t1"] = px_date.isoformat()
            changed = True

    t5_date = _nth_trading_day_after(pred_d, 5)
    if t5_date and row.ret_t5 is None and t5_date <= as_of:
        archive_ok = await _archive_ok(t5_date)
        px_date, rp5, fb_iso = await _resolve_settle_price(
            db, row.symbol, t5_date, pred_d, archive_ok=archive_ok
        )
        if rp5 is not None and rp5 > 0:
            ret5 = (rp5 - baseline) / baseline
            _, hit5, _ = rev.judge_verdict(view, ret5)
            row.ret_t5 = round(ret5, 6)
            row.hit_t5 = hit5
            if fb_iso:
                meta["settle_fallback_date_t5"] = fb_iso
                meta["settle_price_date_t5"] = fb_iso
            elif px_date:
                meta["settle_price_date_t5"] = px_date.isoformat()
            changed = True

    if changed:
        row.meta = meta
        row.settled_at = datetime.now(timezone.utc)
    return changed


def _nth_trading_day_after(start: date, n: int) -> date | None:
    if n <= 0:
        return start
    try:
        from qlib.data import D

        end = start + timedelta(days=n * 3 + 10)
        cal = list(D.calendar(start_time=start.isoformat(), end_time=end.isoformat()))
        days = []
        for ts in cal:
            d = ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
            if d > start:
                days.append(d)
        if len(days) >= n:
            return days[n - 1]
    except Exception:  # noqa: BLE001
        pass
    d = start
    count = 0
    while count < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            count += 1
    return d


def _view_for_direction(direction: str) -> str:
    return "看多" if direction == "long" else "看空"


async def settle_predictions(*, as_of: date | None = None, limit: int = 2000) -> dict[str, Any]:
    """Write ret_t1 / ret_t5 using frozen price_at_predict baseline."""
    today = as_of or date.today()
    factory = get_session_factory()
    settled = 0
    skipped = 0
    skipped_symbols: list[str] = []
    warnings: list[str] = []
    deferred_dates: dict[str, str] = {}
    coverage_cache: dict[str, dict[str, Any]] = {}

    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction)
                .where((AgentPrediction.ret_t1.is_(None)) | (AgentPrediction.ret_t5.is_(None)))
                .order_by(AgentPrediction.predict_date.asc())
                .limit(limit)
            )
        ).scalars().all()
        for row in rows:
            if row.price_at_predict is None:
                skipped += 1
                label = f"{row.symbol}@{row.predict_date}"
                skipped_symbols.append(label)
                warnings.append(f"{label}: no baseline price")
                continue
            if await _settle_row(
                db,
                row,
                as_of=today,
                deferred_dates=deferred_dates,
                coverage_cache=coverage_cache,
            ):
                settled += 1
        await db.commit()

    if skipped:
        logger.warning(
            "settle_predictions skipped %d row(s) without baseline (first 10): %s",
            skipped,
            ", ".join(skipped_symbols[:10]),
        )
    if deferred_dates:
        logger.warning(
            "settle_predictions deferred %d trade date(s) pending archive: %s",
            len(deferred_dates),
            ", ".join(sorted(deferred_dates.keys())[:10]),
        )

    return {
        "ok": True,
        "settled": settled,
        "skipped_no_baseline": skipped,
        "skipped_symbols": skipped_symbols[:50],
        "deferred_archive_pending": deferred_dates,
        "coverage": {k: v for k, v in list(coverage_cache.items())[:20]},
        "warnings": warnings[:20],
        "as_of": today.isoformat(),
    }


async def backfill_missing_baselines(*, dry_run: bool = False) -> dict[str, Any]:
    """Fill price_at_predict for rows missing baseline using PIT as-of predict_date."""
    factory = get_session_factory()
    filled = 0
    blocked = 0
    blocked_rows: list[str] = []
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction).where(AgentPrediction.price_at_predict.is_(None))
            )
        ).scalars().all()
        for row in rows:
            px, px_meta = price_at_predict_pit(row.symbol, row.predict_date)
            if px is not None and _is_finite_number(px):
                filled += 1
                if not dry_run:
                    row.price_at_predict = px
                    meta = dict(row.meta or {})
                    meta.update(px_meta)
                    meta.pop("settle_blocked", None)
                    row.meta = meta
            else:
                blocked += 1
                label = f"{row.symbol}@{row.predict_date}"
                blocked_rows.append(label)
                if not dry_run:
                    meta = dict(row.meta or {})
                    meta["settle_blocked"] = "no_baseline_data"
                    row.meta = meta
        if not dry_run:
            await db.commit()
    return {
        "ok": True,
        "scanned": len(rows),
        "filled": filled,
        "blocked": blocked,
        "blocked_rows": blocked_rows[:50],
        "dry_run": dry_run,
    }


async def reset_polluted_settlements(*, dry_run: bool = True) -> dict[str, Any]:
    """Clear bogus zero-return settlements (archive-before-target contamination)."""
    factory = get_session_factory()
    affected: list[str] = []
    by_predict_date: dict[str, int] = {}
    async with factory() as db:
        rows = (await db.execute(select(AgentPrediction))).scalars().all()
        for row in rows:
            if row.ret_t1 is None:
                continue
            if abs(float(row.ret_t1)) >= 1e-12:
                continue
            if row.hit_t1 is True:
                continue
            polluted = True
            label = f"{row.symbol}@{row.predict_date}"
            affected.append(label)
            key = row.predict_date.isoformat()
            by_predict_date[key] = by_predict_date.get(key, 0) + 1
            if not dry_run:
                meta = dict(row.meta or {})
                row.ret_t1 = None
                row.hit_t1 = None
                row.ret_t5 = None
                row.hit_t5 = None
                row.settled_at = None
                for k in (
                    "settle_price_date_t1",
                    "settle_fallback_date_t1",
                    "settle_price_date_t5",
                    "settle_fallback_date_t5",
                ):
                    meta.pop(k, None)
                row.meta = meta
        if not dry_run:
            await db.commit()
    return {
        "ok": True,
        "dry_run": dry_run,
        "affected_rows": len(affected),
        "by_predict_date": dict(sorted(by_predict_date.items())),
        "affected_sample": affected[:50],
    }


def prediction_row_brief(row: AgentPrediction) -> dict[str, Any]:
    direction = str(row.direction or "long")
    meta = dict(row.meta or {})
    score = row.score
    if score is not None and not _is_finite_number(score):
        score = None
    top_factors = sanitize_top_factors(list(row.top_factors or []))
    return {
        "id": row.id,
        "predict_date": row.predict_date.isoformat(),
        "target_date": row.target_date.isoformat() if row.target_date else None,
        "symbol": row.symbol,
        "name": row.name,
        "direction": direction,
        "regime": row.regime,
        "side": direction,
        "view": _view_for_direction(direction),
        "horizon": row.horizon,
        "source": row.source,
        "confidence": row.confidence,
        "rationale": row.rationale,
        "rank": row.rank,
        "price_at_predict": row.price_at_predict,
        "support_5d": row.support_5d,
        "score": score,
        "top_factors": top_factors,
        "contributions": top_factors,
        "ret_t1": row.ret_t1,
        "ret_t5": row.ret_t5,
        "hit_t1": row.hit_t1,
        "hit_t5": row.hit_t5,
        "hit": row.hit_t1,
        "meta": meta,
        "snapshot_note": meta.get("snapshot_note"),
    }


async def list_daily_predictions(
    *,
    day: date,
    side: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction)
                .where(AgentPrediction.predict_date == day)
                .order_by(AgentPrediction.score.desc().nullslast(), AgentPrediction.rank.asc().nullslast())
            )
        ).scalars().all()
    items = [prediction_row_brief(r) for r in rows]
    side_f = (side or "").strip().lower()
    if side_f in ("long", "short"):
        items = [x for x in items if x.get("direction") == side_f]
    target = items[0].get("target_date") if items else None
    return {
        "predict_date": day.isoformat(),
        "target_date": target,
        "items": items,
        "count": len(items),
        "disclaimer": "模型预测仅供参考，不构成投资建议。",
        "snapshot_hint": "快照字段（现价/5日支撑/因子贡献）自上线日起积累；历史 NULL 显示为 —，不做回填。",
    }


async def list_prediction_dates(*, limit: int = 90) -> dict[str, Any]:
    factory = get_session_factory()
    lim = max(1, min(int(limit), 365))
    try:
        async with factory() as db:
            rows = (
                await db.execute(
                    select(AgentPrediction.predict_date)
                    .distinct()
                    .order_by(AgentPrediction.predict_date.desc())
                    .limit(lim)
                )
            ).all()
    except ProgrammingError as exc:
        if "agent_predictions" in str(exc).lower():
            logger.warning("agent_predictions table missing — run alembic upgrade head")
            return {"dates": [], "count": 0}
        raise
    dates = [r[0].isoformat() for r in rows]
    return {"dates": dates, "count": len(dates)}


async def latest_predictions_from_agent(
    *,
    limit: int = 20,
    offset: int = 0,
    side: str | None = None,
) -> dict[str, Any] | None:
    """Return latest-day board from agent_predictions; None if empty."""
    dates_resp = await list_prediction_dates(limit=1)
    if not dates_resp.get("dates"):
        return None
    day = date.fromisoformat(str(dates_resp["dates"][0])[:10])
    board = await list_daily_predictions(day=day, side=side)
    items = board["items"]
    total = len(items)
    lim = max(1, min(int(limit or 20), 200))
    off = max(0, int(offset or 0))
    board["items"] = items[off : off + lim]
    board["total"] = total
    board["limit"] = lim
    board["offset"] = off
    board["prediction_date"] = board["predict_date"]
    board["side"] = side
    return board
