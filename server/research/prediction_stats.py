"""T+1 prediction scoreboard — hit rate, daily prediction IC, Top20 excess vs HS300."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select

from server.research.composite import PRED_KIND, next_trading_day, spearman_ic
from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard, StockDaily


def live_mean_abs_icir_from_evaluations() -> float | None:
    """Mean |ICIR| over valid factors' latest FactorEvaluation (skip NULL icir)."""
    from sqlalchemy import select

    from server.storage.db_sync import sync_session
    from server.storage.models import Factor, FactorEvaluation

    abs_icirs: list[float] = []
    with sync_session() as db:
        factors = (
            db.execute(
                select(Factor).where(Factor.status == "valid", Factor.formula.is_not(None))
            )
        ).scalars().all()
        for factor in factors:
            ev = (
                db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == factor.id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if ev is None or ev.icir is None:
                continue
            abs_icirs.append(abs(float(ev.icir)))
    if not abs_icirs:
        return None
    return round(sum(abs_icirs) / len(abs_icirs), 6)


def resolve_mean_abs_icir(rows: list[Any]) -> tuple[float | None, str | None]:
    """PIT snapshot from row meta first; else live evaluation fallback."""
    for row in rows:
        meta = getattr(row, "meta", None) or {}
        raw = meta.get("mean_abs_icir")
        if raw is None:
            continue
        try:
            return float(raw), "pit_snapshot"
        except (TypeError, ValueError):
            continue
    live = live_mean_abs_icir_from_evaluations()
    if live is not None:
        return live, "live_eval_fallback"
    return None, None


def _to_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


async def _hs300_ret(db: Any, d0: date, d1: date) -> float | None:
    """Return of SH000300 / 000300 between two dates using stock_daily if present."""
    for sym in ("000300", "SH000300", "399300"):
        r0 = (
            await db.execute(
                select(StockDaily)
                .where(StockDaily.symbol == sym, StockDaily.trade_date <= d0, StockDaily.close.is_not(None))
                .order_by(StockDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        r1 = (
            await db.execute(
                select(StockDaily)
                .where(StockDaily.symbol == sym, StockDaily.trade_date <= d1, StockDaily.close.is_not(None))
                .order_by(StockDaily.trade_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if r0 and r1 and r0.close and r1.close and float(r0.close) > 0:
            return float(r1.close) / float(r0.close) - 1.0
    return None


async def latest_predictions(
    *,
    limit: int = 20,
    offset: int = 0,
    side: str | None = None,
) -> dict[str, Any]:
    import logging

    from server.research.composite import _to_a_code, enrich_prediction_market_fields

    log = logging.getLogger("alphaflow.predictions")
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(800))
        ).scalars().all()
    pred_rows = [r for r in rows if (r.meta or {}).get("kind") == PRED_KIND]
    if not pred_rows:
        return {
            "items": [],
            "prediction_date": None,
            "target_date": None,
            "count": 0,
            "total": 0,
            "limit": limit,
            "offset": offset,
        }
    latest_day = max(
        (_to_date((r.meta or {}).get("prediction_date")) or r.created_at.date() for r in pred_rows),
        default=None,
    )
    items = []
    target = None
    seen: set[tuple[str, str]] = set()
    for r in pred_rows:
        meta = dict(r.meta or {})
        pd = _to_date(meta.get("prediction_date"))
        if latest_day and pd != latest_day:
            continue
        code = _to_a_code(str(r.symbol or ""))
        side_v = str(meta.get("side") or "")
        dedupe_key = (code, side_v)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        target = target or meta.get("target_date")
        rr = r.review_result if isinstance(r.review_result, dict) else None
        items.append(
            {
                "id": r.id,
                "symbol": code or r.symbol,
                "name": meta.get("name"),
                "last": meta.get("last"),
                "support_ma5": meta.get("support_ma5"),
                "view": r.view,
                "side": meta.get("side"),
                "score": meta.get("score"),
                "rank": meta.get("rank"),
                "contributions": meta.get("contributions") or [],
                "prediction_date": meta.get("prediction_date"),
                "target_date": meta.get("target_date"),
                "hit": rr.get("hit") if rr else None,
                "verdict": rr.get("verdict") if rr else None,
                "review_date": rr.get("review_date") if rr else None,
            }
        )
    side_f = (side or "").strip().lower()
    if side_f in ("long", "short"):
        items = [x for x in items if str(x.get("side") or "").lower() == side_f]
    items.sort(key=lambda x: (0 if x.get("side") == "long" else 1, x.get("rank") or 99))
    total = len(items)
    lim = max(1, min(int(limit or 20), 200))
    off = max(0, int(offset or 0))
    items = items[off : off + lim]

    # Refresh name / last / MA5 off the event loop (sync psycopg)
    if items:
        syms = [str(it.get("symbol") or "") for it in items]

        def _enrich() -> dict[str, dict[str, Any]]:
            return enrich_prediction_market_fields(syms, as_of=latest_day)

        try:
            market = await asyncio.to_thread(_enrich)
        except Exception as exc:  # noqa: BLE001
            log.warning("prediction market enrich failed: %s", exc)
            market = {}
        for it in items:
            code = _to_a_code(str(it.get("symbol") or ""))
            if code:
                it["symbol"] = code
            m = market.get(code) or {}
            if m.get("name"):
                it["name"] = m["name"]
            if m.get("last") is not None:
                it["last"] = m["last"]
            if m.get("support_ma5") is not None:
                it["support_ma5"] = m["support_ma5"]

    return {
        "items": items,
        "prediction_date": latest_day.isoformat() if latest_day else None,
        "target_date": target,
        "count": len(items),
        "total": total,
        "limit": lim,
        "offset": off,
        "side": side_f or None,
        "disclaimer": "模型预测仅供参考，不构成投资建议。",
    }


def _review_label(rr: dict[str, Any] | None) -> str:
    if not rr:
        return "待回检"
    hit = rr.get("hit")
    if hit is True:
        return "命中"
    if hit is False:
        return "未中"
    return "待回检"


def _side_label(side: Any, view: Any = None) -> str:
    s = str(side or "").lower()
    if s == "long" or str(view or "") == "看多":
        return "看多"
    if s == "short" or str(view or "") == "看空":
        return "看空"
    return str(view or side or "")


async def prediction_for_symbol(
    symbol: str | None = None,
    *,
    days: int = 10,
) -> dict[str, Any]:
    """Latest T+1 prediction + recent track record for one symbol.

    Reuses analysis_cards meta.kind=t1_prediction (same pool as latest_predictions).
    Without symbol, returns the latest prediction board (no per-symbol track record).
    """
    from server.research.composite import _to_a_code, enrich_prediction_market_fields

    days = max(1, min(int(days or 10), 60))
    disclaimer = "模型预测仅供参考，不代表收益承诺。"
    code = _to_a_code(str(symbol or "").strip()) if symbol else ""
    if symbol and not code:
        return {
            "ok": False,
            "error": "invalid_symbol",
            "symbol": symbol,
            "latest": None,
            "history": [],
            "hit_rate": None,
            "count": 0,
            "disclaimer": disclaimer,
        }

    if not code:
        board = await latest_predictions(limit=40)
        return {
            "ok": True,
            "symbol": None,
            "latest": None,
            "board": board,
            "history": [],
            "hit_rate": None,
            "judged": 0,
            "hits": 0,
            "count": int(board.get("count") or 0),
            "prediction_date": board.get("prediction_date"),
            "target_date": board.get("target_date"),
            "message": "未指定 symbol，已返回最新交易日预测榜；单票战绩请传 symbol。",
            "disclaimer": disclaimer,
        }

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(3000))
        ).scalars().all()

    pred_rows = [
        r
        for r in rows
        if (r.meta or {}).get("kind") == PRED_KIND
        and _to_a_code(str(r.symbol or "")) == code
    ]

    if not pred_rows:
        return {
            "ok": True,
            "symbol": code,
            "latest": None,
            "history": [],
            "hit_rate": None,
            "judged": 0,
            "hits": 0,
            "count": 0,
            "message": f"标的 {code} 暂无 T+1 预测卡片",
            "disclaimer": disclaimer,
        }

    # Prefer last `days` distinct prediction dates
    by_day: dict[str, list[Any]] = {}
    for r in pred_rows:
        key = str((r.meta or {}).get("prediction_date") or "")[:10]
        if key:
            by_day.setdefault(key, []).append(r)
    keep_days = sorted(by_day.keys())[-days:]
    history: list[dict[str, Any]] = []
    for day in reversed(keep_days):
        for r in by_day[day]:
            meta = dict(r.meta or {})
            rr = r.review_result if isinstance(r.review_result, dict) else None
            side = meta.get("side")
            view = r.view
            history.append(
                {
                    "id": r.id,
                    "symbol": code,
                    "prediction_date": meta.get("prediction_date"),
                    "target_date": meta.get("target_date"),
                    "side": side,
                    "side_label": _side_label(side, view),
                    "view": view,
                    "score": meta.get("score"),
                    "rank": meta.get("rank"),
                    "hit": rr.get("hit") if rr else None,
                    "verdict": rr.get("verdict") if rr else None,
                    "result_label": _review_label(rr),
                    "confidence": r.confidence,
                }
            )

    latest_day = max(
        (_to_date((r.meta or {}).get("prediction_date")) or r.created_at.date() for r in pred_rows),
        default=None,
    )
    latest_card = None
    for r in pred_rows:
        pd = _to_date((r.meta or {}).get("prediction_date"))
        if latest_day and pd == latest_day:
            latest_card = r
            break
    if latest_card is None:
        latest_card = pred_rows[0]

    meta = dict(latest_card.meta or {})
    contribs = meta.get("contributions") or []
    side = meta.get("side")
    view = latest_card.view
    latest = {
        "id": latest_card.id,
        "symbol": code,
        "name": meta.get("name"),
        "prediction_date": meta.get("prediction_date"),
        "target_date": meta.get("target_date"),
        "side": side,
        "side_label": _side_label(side, view),
        "view": view,
        "score": meta.get("score"),
        "rank": meta.get("rank"),
        "confidence": latest_card.confidence,
        "confidence_note": meta.get("confidence_note"),
        "factor_count": len(contribs) if isinstance(contribs, list) and contribs else None,
        "mean_abs_icir": meta.get("mean_abs_icir"),
        "contributions": contribs,
        "last": meta.get("last"),
        "support_ma5": meta.get("support_ma5"),
    }

    try:
        as_of = _to_date(latest.get("prediction_date"))

        def _enrich() -> dict[str, dict[str, Any]]:
            return enrich_prediction_market_fields([code], as_of=as_of)

        market = await asyncio.to_thread(_enrich)
        m = market.get(code) or {}
        if m.get("name"):
            latest["name"] = m["name"]
        if m.get("last") is not None:
            latest["last"] = m["last"]
        if m.get("support_ma5") is not None:
            latest["support_ma5"] = m["support_ma5"]
    except Exception:  # noqa: BLE001
        pass

    judged = [h for h in history if h.get("hit") in (True, False)]
    hits = sum(1 for h in judged if h.get("hit") is True)
    hit_rate = (hits / len(judged)) if judged else None

    return {
        "ok": True,
        "symbol": code,
        "latest": latest,
        "history": history,
        "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
        "judged": len(judged),
        "hits": hits,
        "count": len(history),
        "prediction_date": latest.get("prediction_date"),
        "target_date": latest.get("target_date"),
        "disclaimer": disclaimer,
    }


def _build_diag_message(diag: dict[str, Any]) -> str | None:
    n = int(diag.get("pred_cards") or 0)
    judged = int(diag.get("judged") or 0)
    no_price = int(diag.get("no_price") or 0)
    unreviewed = int(diag.get("unreviewed") or 0)
    bench_missing = bool(diag.get("bench_missing"))
    if n == 0:
        return "窗口内无预测卡片。等待 T+1 预测任务，或点「立即生成」。"
    if judged == 0 and no_price > 0:
        return (
            f"{n} 张预测卡中 {no_price} 张因缺 target_date 收盘价未判定，"
            "请先补齐收盘数据（stock_daily）后重新回检。"
        )
    if judged == 0 and unreviewed > 0:
        return (
            f"{n} 张预测卡中 {unreviewed} 张尚未回检（hit 未判定）。"
            "请运行卡片回检任务或 POST /api/memory/cards/review。"
        )
    if judged == 0:
        return f"{n} 张预测卡均无有效命中判定，请检查回检与收盘数据。"
    if bench_missing:
        return (
            f"已判定 {judged}/{n} 张；沪深300（000300）日线不足，"
            "累计超额曲线暂不可用。请执行：python scripts/backfill_stock_daily.py --indices"
        )
    return None


def compute_prediction_diag(
    pred_cards: list[AnalysisCard],
    *,
    hs300_rows: int,
    bench_probe_ok: bool,
) -> dict[str, Any]:
    """Count judged / no_price / unreviewed for empty-state diagnostics."""
    judged = 0
    no_price = 0
    unreviewed = 0
    for c in pred_cards:
        rr = c.review_result if isinstance(c.review_result, dict) else None
        if not rr:
            unreviewed += 1
            continue
        verdict = str(rr.get("verdict") or "")
        hit = rr.get("hit")
        if verdict == "no_price":
            no_price += 1
        elif hit in (True, False):
            judged += 1
        else:
            unreviewed += 1
    bench_missing = (hs300_rows < 60) or (not bench_probe_ok)
    diag: dict[str, Any] = {
        "pred_cards": len(pred_cards),
        "judged": judged,
        "no_price": no_price,
        "unreviewed": unreviewed,
        "bench_missing": bench_missing,
        "hs300_rows": hs300_rows,
    }
    diag["message"] = _build_diag_message(diag)
    return diag


async def prediction_stats(*, days: int = 30) -> dict[str, Any]:
    """Scoreboard from ``agent_predictions`` only (settled T+1 sample, PIT discipline)."""
    from server.storage.models import AgentPrediction

    days = max(5, min(int(days), 120))
    cutoff = date.today() - timedelta(days=days * 2)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction)
                .where(AgentPrediction.predict_date >= cutoff)
                .order_by(AgentPrediction.predict_date.asc())
            )
        ).scalars().all()

        hs300_rows = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(StockDaily)
                    .where(StockDaily.symbol == "000300", StockDaily.close.is_not(None))
                )
            ).scalar_one()
            or 0
        )
        probe_end = date.today()
        probe_start = probe_end - timedelta(days=14)
        bench_probe = await _hs300_ret(db, probe_start, probe_end)
        bench_probe_ok = bench_probe is not None

        by_day: dict[str, list[AgentPrediction]] = {}
        for r in rows:
            by_day.setdefault(r.predict_date.isoformat(), []).append(r)

        daily: list[dict[str, Any]] = []
        hit_curve: list[dict[str, Any]] = []
        excess_curve: list[dict[str, Any]] = []
        cum_excess = 0.0

        for day in sorted(by_day.keys())[-days:]:
            group = by_day[day]
            reviewed = [c for c in group if c.hit_t1 in (True, False)]
            hits = sum(1 for c in reviewed if c.hit_t1 is True)
            hit_rate = (hits / len(reviewed)) if reviewed else None

            scores_ic = [float(c.score) for c in reviewed if c.score is not None and c.ret_t1 is not None]
            rets_ic = [float(c.ret_t1) for c in reviewed if c.score is not None and c.ret_t1 is not None]
            pic = spearman_ic(scores_ic, rets_ic) if len(scores_ic) >= 5 else None

            longs = [
                c
                for c in group
                if c.direction == "long" and c.ret_t1 is not None
            ]
            basket = None
            bench = None
            day_excess = None
            if longs:
                basket = float(sum(float(c.ret_t1) for c in longs) / len(longs))
                pred_d = date.fromisoformat(day)
                tgt = longs[0].target_date or next_trading_day(pred_d)
                bench = await _hs300_ret(db, pred_d, tgt)
                if basket is not None and bench is not None:
                    day_excess = basket - bench
                    cum_excess += day_excess

            daily.append(
                {
                    "prediction_date": day,
                    "n": len(group),
                    "reviewed": len(reviewed),
                    "hits": hits,
                    "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
                    "prediction_ic": round(pic, 4) if pic is not None else None,
                    "basket_ret": round(basket, 6) if basket is not None else None,
                    "bench_ret": round(bench, 6) if bench is not None else None,
                    "excess": round(day_excess, 6) if day_excess is not None else None,
                }
            )
            if hit_rate is not None:
                hit_curve.append({"date": day, "hit_rate": round(hit_rate, 4)})
            if day_excess is not None:
                excess_curve.append(
                    {"date": day, "cum_excess": round(cum_excess, 6), "excess": round(day_excess, 6)}
                )

        all_reviewed = [c for c in rows if c.hit_t1 in (True, False)]
        overall_hits = sum(1 for c in all_reviewed if c.hit_t1 is True)
        overall_rate = (overall_hits / len(all_reviewed)) if all_reviewed else None

        def _rate(subset: list[AgentPrediction]) -> dict[str, Any]:
            judged = [c for c in subset if c.hit_t1 in (True, False)]
            h = sum(1 for c in judged if c.hit_t1 is True)
            r = (h / len(judged)) if judged else None
            return {"reviewed": len(judged), "hits": h, "hit_rate": round(r, 4) if r is not None else None}

        by_direction = {
            "long": _rate([c for c in rows if c.direction == "long"]),
            "short": _rate([c for c in rows if c.direction == "short"]),
        }
        by_regime = {
            "bull": _rate([c for c in rows if (c.regime or "bull") == "bull"]),
            "bear": _rate([c for c in rows if c.regime == "bear"]),
        }

        pending = sum(1 for c in rows if c.hit_t1 is None and c.ret_t1 is None)
        mean_icir, mean_icir_source = resolve_mean_abs_icir(rows)

        diag = {
            "source": "agent_predictions",
            "pred_rows": len(rows),
            "judged": len(all_reviewed),
            "pending_settle": pending,
            "bench_missing": (hs300_rows < 60) or (not bench_probe_ok),
            "hs300_rows": hs300_rows,
        }
        if len(all_reviewed) == 0 and pending > 0:
            diag["message"] = f"{len(rows)} 条预测中 {pending} 条待结算（T+1 归档完成后自动回检）。"
        elif len(all_reviewed) == 0:
            diag["message"] = "窗口内无已结算预测样本。"
        elif diag["bench_missing"]:
            diag["message"] = "沪深300 基准日线不足，累计超额曲线暂不可用。"
        else:
            diag["message"] = None

    return {
        "days": days,
        "source": "agent_predictions",
        "methodology": (
            "命中率 = agent_predictions 已结算 T+1（hit_t1 非空）样本；"
            "中性带阈值 0（看多 ret>0 命中）；按 predict_date 聚合；"
            "分方向/分 regime 见 by_direction / by_regime。"
        ),
        "overall_hit_rate": round(overall_rate, 4) if overall_rate is not None else None,
        "overall_hits": overall_hits,
        "overall_reviewed": len(all_reviewed),
        "by_direction": by_direction,
        "by_regime": by_regime,
        "mean_abs_icir": mean_icir,
        "mean_abs_icir_source": mean_icir_source,
        "daily": daily,
        "hit_curve": hit_curve,
        "ic_bars": [{"date": d["prediction_date"], "prediction_ic": d["prediction_ic"]} for d in daily],
        "excess_curve": excess_curve,
        "diag": diag,
        "disclaimer": "多因子模型输出；模型预测仅供参考，不构成投资建议。",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


async def _prediction_stats_legacy_cards(*, days: int = 30) -> dict[str, Any]:
    """Legacy analysis_cards scoreboard (deprecated for UI)."""
    days = max(5, min(int(days), 120))
    cutoff = date.today() - timedelta(days=days * 2)  # calendar buffer
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(2000))
        ).scalars().all()
        pred_cards = [
            r
            for r in rows
            if (r.meta or {}).get("kind") == PRED_KIND
            and (_to_date((r.meta or {}).get("prediction_date")) or date.min) >= cutoff
        ]

        hs300_rows = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(StockDaily)
                    .where(StockDaily.symbol == "000300", StockDaily.close.is_not(None))
                )
            ).scalar_one()
            or 0
        )
        # Probe: any recent 5-trading-day window should resolve if history is present
        probe_end = date.today()
        probe_start = probe_end - timedelta(days=14)
        bench_probe = await _hs300_ret(db, probe_start, probe_end)
        bench_probe_ok = bench_probe is not None

        # Daily aggregates
        by_day: dict[str, list[AnalysisCard]] = {}
        for r in pred_cards:
            key = str((r.meta or {}).get("prediction_date") or "")[:10]
            if key:
                by_day.setdefault(key, []).append(r)

        daily: list[dict[str, Any]] = []
        hit_curve: list[dict[str, Any]] = []
        excess_curve: list[dict[str, Any]] = []
        cum_excess = 0.0

        for day in sorted(by_day.keys())[-days:]:
            group = by_day[day]
            reviewed = [
                c
                for c in group
                if isinstance(c.review_result, dict) and c.review_result.get("hit") in (True, False)
            ]
            hits = sum(1 for c in reviewed if c.review_result.get("hit") is True)  # type: ignore[union-attr]
            hit_rate = (hits / len(reviewed)) if reviewed else None
            scores = [
                float(c.review_result.get("prediction_score") or (c.meta or {}).get("score") or 0)  # type: ignore[union-attr]
                for c in reviewed
                if c.review_result.get("pct_change") is not None  # type: ignore[union-attr]
            ]
            rets = [
                float(c.review_result["pct_change"])  # type: ignore[index]
                for c in reviewed
                if c.review_result.get("pct_change") is not None  # type: ignore[union-attr]
            ]
            # Prefer stored prediction_ic
            stored_ic = None
            for c in reviewed:
                if isinstance(c.review_result, dict) and c.review_result.get("prediction_ic") is not None:
                    stored_ic = float(c.review_result["prediction_ic"])
                    break
            pic = stored_ic if stored_ic is not None else spearman_ic(scores, rets)

            # Top20 long basket excess vs HS300
            longs = [
                c
                for c in group
                if (c.meta or {}).get("side") == "long"
                and isinstance(c.review_result, dict)
                and c.review_result.get("pct_change") is not None
            ]
            basket = None
            bench = None
            day_excess = None
            if longs:
                basket = float(sum(float(c.review_result["pct_change"]) for c in longs) / len(longs))  # type: ignore[index]
                pred_d = _to_date(day)
                tgt = _to_date((longs[0].meta or {}).get("target_date"))
                if pred_d and tgt:
                    bench = await _hs300_ret(db, pred_d, tgt)
                if basket is not None and bench is not None:
                    day_excess = basket - bench
                    cum_excess += day_excess

            daily.append(
                {
                    "prediction_date": day,
                    "n": len(group),
                    "reviewed": len(reviewed),
                    "hits": hits,
                    "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
                    "prediction_ic": round(pic, 4) if pic is not None else None,
                    "basket_ret": round(basket, 6) if basket is not None else None,
                    "bench_ret": round(bench, 6) if bench is not None else None,
                    "excess": round(day_excess, 6) if day_excess is not None else None,
                }
            )
            if hit_rate is not None:
                hit_curve.append({"date": day, "hit_rate": round(hit_rate, 4)})
            if day_excess is not None:
                excess_curve.append({"date": day, "cum_excess": round(cum_excess, 6), "excess": round(day_excess, 6)})

        # Overall
        all_reviewed = [
            c
            for c in pred_cards
            if isinstance(c.review_result, dict) and c.review_result.get("hit") in (True, False)
        ]
        overall_hits = sum(1 for c in all_reviewed if c.review_result.get("hit") is True)  # type: ignore[union-attr]
        overall_rate = (overall_hits / len(all_reviewed)) if all_reviewed else None
        mean_icir, mean_icir_source = resolve_mean_abs_icir(pred_cards)

        diag = compute_prediction_diag(
            pred_cards, hs300_rows=hs300_rows, bench_probe_ok=bench_probe_ok
        )

    return {
        "days": days,
        "overall_hit_rate": round(overall_rate, 4) if overall_rate is not None else None,
        "overall_hits": overall_hits,
        "overall_reviewed": len(all_reviewed),
        "mean_abs_icir": mean_icir,
        "mean_abs_icir_source": mean_icir_source,
        "daily": daily,
        "hit_curve": hit_curve,
        "ic_bars": [{"date": d["prediction_date"], "prediction_ic": d["prediction_ic"]} for d in daily],
        "excess_curve": excess_curve,
        "diag": diag,
        "disclaimer": "多因子模型输出；模型预测仅供参考，不构成投资建议。",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


async def prediction_growth_for_role(role_id: str = "quant_researcher") -> dict[str, Any]:
    stats = await prediction_stats(days=30)
    return {
        "role_id": role_id,
        "dimension": "prediction",
        "hit_rate_30d": stats.get("overall_hit_rate"),
        "reviewed": stats.get("overall_reviewed"),
        "hits": stats.get("overall_hits"),
        "mean_abs_icir": stats.get("mean_abs_icir"),
        "report": (
            f"预测维度：近窗命中率 {((stats.get('overall_hit_rate') or 0) * 100):.0f}% "
            f"（{stats.get('overall_hits')}/{stats.get('overall_reviewed')}），"
            f"历史平均|ICIR|={stats.get('mean_abs_icir') or '—'}。"
            "模型预测仅供参考。"
        ),
    }
