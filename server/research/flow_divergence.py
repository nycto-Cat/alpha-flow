"""量价/量能背离检测：真实大单优先，估算降级为量能结构信号。"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

import pandas as pd
from sqlalchemy import select

from server.market.capital_flow import SCOPE_STOCK
from server.market.quote_fields import SEALED_DIVERGENCE_NOTE
from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard, CapitalFlow, StockDaily

logger = logging.getLogger(__name__)

KIND = "flow_divergence"
DIR_UP_OUT = "price_up_flow_out"
DIR_DOWN_IN = "price_down_flow_in"
CALIBER_REAL = "real_main"  # 真实源·主力/大单（main_net_inflow）
CALIBER_EST = "volume_est"  # 量能估算
CALIBER_LABEL = {
    CALIBER_REAL: "真实源",
    CALIBER_EST: "量能估算",
}
# 估算口径统一话术（禁止出货/派发等措辞）
EST_UP_OUT_TEXT = "量能结构偏弱（上涨缩量下跌放量），信心不足"
EST_DOWN_IN_TEXT = "量能结构偏强（下跌缩量上涨放量），信心不足"

PRICE_THRESHOLD = 5.0  # percent
MIN_DAYS = 5
SOURCE = "capital_flow.divergence"

Direction = Literal["price_up_flow_out", "price_down_flow_in"]
Caliber = Literal["real_main", "volume_est"]


def _streak_from_end(nets: list[float]) -> int:
    if not nets:
        return 0
    last = nets[-1]
    if last == 0:
        return 0
    sign = 1 if last > 0 else -1
    streak = 0
    for v in reversed(nets):
        if sign > 0 and v > 0:
            streak += 1
        elif sign < 0 and v < 0:
            streak += 1
        else:
            break
    return streak


def resolve_window_nets(
    *,
    main_nets: list[float | None],
    est_nets: list[float | None],
    net_inflows: list[float],
) -> tuple[list[float], Caliber]:
    """Prefer main_net_inflow when全部非空 → 真实大单；否则量能估算。"""
    if len(main_nets) >= MIN_DAYS and all(v is not None for v in main_nets[-MIN_DAYS:]):
        return [float(v) for v in main_nets[-MIN_DAYS:]], CALIBER_REAL  # type: ignore[misc]
    nets: list[float] = []
    src = est_nets if len(est_nets) >= MIN_DAYS else [None] * MIN_DAYS
    base = net_inflows[-MIN_DAYS:]
    for i in range(MIN_DAYS):
        e = src[-(MIN_DAYS - i)] if len(src) >= MIN_DAYS else None
        if e is not None:
            nets.append(float(e))
        else:
            nets.append(float(base[i]))
    return nets, CALIBER_EST


def detect_divergence_for_symbol(
    *,
    closes: list[float],
    nets: list[float],
    caliber: Caliber,
) -> dict[str, Any] | None:
    """Pure detector. closes length >= MIN_DAYS+1; nets length >= MIN_DAYS."""
    if len(nets) < MIN_DAYS or len(closes) < MIN_DAYS + 1:
        return None
    c0 = float(closes[-(MIN_DAYS + 1)])
    c1 = float(closes[-1])
    if c0 <= 0 or not (c0 == c0 and c1 == c1):
        return None
    price_chg = (c1 / c0 - 1.0) * 100.0
    net_sum = float(sum(nets[-MIN_DAYS:]))
    streak = _streak_from_end(nets)

    direction: Direction | None = None
    if price_chg > PRICE_THRESHOLD and net_sum < 0:
        direction = DIR_UP_OUT
    elif price_chg < -PRICE_THRESHOLD and net_sum > 0:
        direction = DIR_DOWN_IN
    else:
        return None

    caliber_label = CALIBER_LABEL[caliber]
    if caliber == CALIBER_REAL:
        if direction == DIR_UP_OUT:
            direction_label = "价涨资出"
            severity = "warn"
            view = "看空"
            narrative = "近5日上涨且主力净流入（真实源）合计为负（主被动盘口径背离）"
        else:
            direction_label = "价跌资进"
            severity = "info"
            view = "看多"
            narrative = "近5日下跌且主力净流入（真实源）合计为正（主被动盘口径背离）"
    else:
        # 量能估算：降级措辞，禁止出货/派发
        severity = "info"
        view = "关注"
        if direction == DIR_UP_OUT:
            direction_label = "量能结构偏弱"
            narrative = EST_UP_OUT_TEXT
        else:
            direction_label = "量能结构偏强"
            narrative = EST_DOWN_IN_TEXT

    return {
        "direction": direction,
        "direction_label": direction_label,
        "severity": severity,
        "view": view,
        "price_chg_5d": price_chg,
        "net_inflow_5d": net_sum,
        "streak": streak,
        "caliber": caliber,
        "caliber_label": caliber_label,
        "narrative": narrative,
        "method_label": caliber_label,  # backward-compatible alias
    }


def detect_single_day_caliber_split(
    *,
    prev_close: float,
    close: float,
    main_net: float | None,
    est_net: float | None,
) -> dict[str, Any] | None:
    """涨停/大涨 + 主力真实净流出 + 与量价估算符号相反 → 价涨资出（真实源）。"""
    if main_net is None or est_net is None:
        return None
    if main_net >= 0 or est_net <= 0:
        return None
    if prev_close <= 0 or close <= 0:
        return None
    price_chg = (float(close) / float(prev_close) - 1.0) * 100.0
    if price_chg < PRICE_THRESHOLD:
        return None
    return {
        "direction": DIR_UP_OUT,
        "direction_label": "价涨资出",
        "severity": "warn",
        "view": "看空",
        "price_chg_5d": price_chg,  # 单日涨幅；字段名兼容卡片模板
        "net_inflow_5d": float(main_net),
        "streak": 1,
        "caliber": CALIBER_REAL,
        "caliber_label": CALIBER_LABEL[CALIBER_REAL],
        "narrative": (
            "价格大涨但主力口径（真实源）净流出，与量价估算符号相反；"
            "常见于借涨停/拉升后主力净挂单、散户接盘，或主动性口径统计差异"
        ),
        "method_label": CALIBER_LABEL[CALIBER_REAL],
        "caliber_split": True,
        "window": "1d",
    }


def apply_limit_state_gate(
    hit: dict[str, Any] | None,
    limit_state: str | None,
) -> dict[str, Any] | None:
    """封板伪象：一字板跳过价涨资出；触板封住保留但降可信度。"""
    if not hit:
        return None
    state = str(limit_state or "")
    if hit.get("direction") != DIR_UP_OUT:
        if state:
            hit = {**hit, "limit_state": state}
        return hit
    if state == "sealed_all_day":
        return None
    if state == "sealed":
        narrative = str(hit.get("narrative") or "")
        note = SEALED_DIVERGENCE_NOTE
        if note not in narrative:
            narrative = f"{narrative}；{note}" if narrative else note
        return {
            **hit,
            "limit_state": state,
            "signal_confidence": "medium",
            "narrative": narrative,
            "severity": "info" if hit.get("caliber") == CALIBER_EST else hit.get("severity"),
            "confidence_note": note,
        }
    if state:
        return {**hit, "limit_state": state}
    return hit


def detect_divergence_frame(
    flow_df: pd.DataFrame,
    close_df: pd.DataFrame,
    *,
    asof: date | None = None,
) -> list[dict[str, Any]]:
    """flow_df: symbol, trade_date, net_inflow, main_net_inflow, est_net_inflow, method[, limit_state].

    Prefer main_net_inflow（真实源）over est；另检测单日双口径分歧
   （价涨/涨停且主力净流出、估算净流入）。
    sealed_all_day 跳过价涨资出；sealed 保留并注明可信度中等。
    """
    if flow_df is None or flow_df.empty or close_df is None or close_df.empty:
        return []
    hits: list[dict[str, Any]] = []
    symbols = sorted(set(flow_df["symbol"].astype(str)) & set(close_df["symbol"].astype(str)))
    has_limit_col = "limit_state" in flow_df.columns
    for sym in symbols:
        f = flow_df[flow_df["symbol"] == sym].sort_values("trade_date")
        c = close_df[close_df["symbol"] == sym].sort_values("trade_date")
        if asof is not None:
            f = f[f["trade_date"] <= asof]
            c = c[c["trade_date"] <= asof]
        if len(f) < 1 or len(c) < 2:
            continue

        last_d = f["trade_date"].iloc[-1]
        last_flow = f.iloc[-1]
        limit_state = None
        if has_limit_col:
            ls = last_flow.get("limit_state")
            if ls is not None and str(ls) not in {"", "nan", "None"}:
                limit_state = str(ls)

        hit: dict[str, Any] | None = None

        # 5 日窗口（main_net 优先）
        if len(f) >= MIN_DAYS and len(c) >= MIN_DAYS + 1:
            f_tail = f.tail(MIN_DAYS)
            c_upto = c[c["trade_date"] <= last_d].tail(MIN_DAYS + 1)
            if len(c_upto) >= MIN_DAYS + 1:
                main_nets: list[float | None] = []
                est_nets: list[float | None] = []
                net_inflows: list[float] = []
                for r in f_tail.itertuples():
                    main_nets.append(
                        float(r.main_net_inflow) if pd.notna(r.main_net_inflow) else None
                    )
                    est_nets.append(
                        float(r.est_net_inflow) if pd.notna(r.est_net_inflow) else None
                    )
                    net_inflows.append(float(r.net_inflow))

                nets, caliber = resolve_window_nets(
                    main_nets=main_nets, est_nets=est_nets, net_inflows=net_inflows
                )
                closes = [
                    float(x)
                    for x in c_upto["close"].tolist()
                    if x is not None and float(x) == float(x)
                ]
                if len(closes) >= MIN_DAYS + 1:
                    hit = detect_divergence_for_symbol(
                        closes=closes, nets=nets, caliber=caliber
                    )
                    if hit:
                        hit = {**hit, "window": "5d", "caliber_split": False}

        # 单日双口径：涨停/大涨 + 真实主力流出 + 估算流入
        if hit is None:
            c_upto = c[c["trade_date"] <= last_d].tail(2)
            if len(c_upto) >= 2:
                prev_close = float(c_upto["close"].iloc[0])
                close = float(c_upto["close"].iloc[-1])
                main_v = (
                    float(last_flow["main_net_inflow"])
                    if pd.notna(last_flow.get("main_net_inflow"))
                    else None
                )
                est_v = (
                    float(last_flow["est_net_inflow"])
                    if pd.notna(last_flow.get("est_net_inflow"))
                    else None
                )
                hit = detect_single_day_caliber_split(
                    prev_close=prev_close,
                    close=close,
                    main_net=main_v,
                    est_net=est_v,
                )

        hit = apply_limit_state_gate(hit, limit_state)
        if not hit:
            continue
        hits.append(
            {
                "symbol": normalize_symbol(sym),
                "trade_date": last_d.isoformat()
                if hasattr(last_d, "isoformat")
                else str(last_d)[:10],
                **hit,
            }
        )
    # Real-main first, then stronger |price|
    hits.sort(
        key=lambda x: (
            0 if x.get("caliber") == CALIBER_REAL else 1,
            -abs(float(x["price_chg_5d"])),
            -abs(float(x["net_inflow_5d"])),
        )
    )
    return hits


async def _recent_stock_dates(n: int) -> list[date]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CapitalFlow.trade_date)
                .where(CapitalFlow.scope == SCOPE_STOCK)
                .distinct()
                .order_by(CapitalFlow.trade_date.desc())
                .limit(max(n, MIN_DAYS + 2))
            )
        ).all()
    return sorted(r[0] for r in rows)


async def scan_flow_divergence(
    *,
    trade_date: date | None = None,
    days: int = MIN_DAYS,
    top_n: int = 50,
) -> dict[str, Any]:
    days = max(MIN_DAYS, min(int(days or MIN_DAYS), 20))
    top_n = max(1, min(int(top_n or 50), 200))
    dates = await _recent_stock_dates(days + 2)
    if trade_date is not None:
        dates = [d for d in dates if d <= trade_date]
    if len(dates) < days + 1:
        return {
            "ok": True,
            "trade_date": trade_date.isoformat() if trade_date else None,
            "items": [],
            "count": 0,
            "note": "样本量不足",
            "hit_stats_by_caliber": await divergence_hit_stats_by_caliber(),
        }
    asof = trade_date or dates[-1]
    window = dates[-(days + 2) :]
    factory = get_session_factory()
    async with factory() as db:
        flow_rows = (
            await db.execute(
                select(
                    CapitalFlow.scope_key,
                    CapitalFlow.trade_date,
                    CapitalFlow.net_inflow,
                    CapitalFlow.main_net_inflow,
                    CapitalFlow.est_net_inflow,
                    CapitalFlow.method,
                    CapitalFlow.meta,
                ).where(
                    CapitalFlow.scope == SCOPE_STOCK,
                    CapitalFlow.trade_date.in_(window),
                )
            )
        ).all()
        close_rows = (
            await db.execute(
                select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close).where(
                    StockDaily.trade_date.in_(window),
                    StockDaily.close.is_not(None),
                )
            )
        ).all()

    if not flow_rows or not close_rows:
        return {
            "ok": True,
            "trade_date": asof.isoformat(),
            "items": [],
            "count": 0,
            "hit_stats_by_caliber": await divergence_hit_stats_by_caliber(),
        }

    flow_df = pd.DataFrame(
        [
            {
                "symbol": normalize_symbol(r.scope_key),
                "trade_date": r.trade_date,
                "net_inflow": r.net_inflow,
                "main_net_inflow": r.main_net_inflow,
                "est_net_inflow": r.est_net_inflow,
                "method": r.method,
                "limit_state": (r.meta or {}).get("limit_state") if isinstance(r.meta, dict) else None,
            }
            for r in flow_rows
        ]
    )
    close_df = pd.DataFrame(
        [
            {
                "symbol": normalize_symbol(r.symbol),
                "trade_date": r.trade_date,
                "close": r.close,
            }
            for r in close_rows
        ]
    )
    items = detect_divergence_frame(flow_df, close_df, asof=asof)[:top_n]
    by_cal = {
        CALIBER_REAL: sum(1 for x in items if x.get("caliber") == CALIBER_REAL),
        CALIBER_EST: sum(1 for x in items if x.get("caliber") == CALIBER_EST),
    }
    return {
        "ok": True,
        "trade_date": asof.isoformat(),
        "days": days,
        "items": items,
        "count": len(items),
        "count_by_caliber": by_cal,
        "price_threshold_pct": PRICE_THRESHOLD,
        "hit_stats_by_caliber": await divergence_hit_stats_by_caliber(),
    }


async def divergence_hit_stats_by_caliber() -> dict[str, Any]:
    """回检命中率按口径拆分：真实大单 vs 量能估算。"""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AnalysisCard)
                .where(AnalysisCard.created_by == "data_analyst")
                .order_by(AnalysisCard.created_at.desc())
                .limit(5000)
            )
        ).scalars().all()

    buckets: dict[str, dict[str, Any]] = {
        CALIBER_REAL: {
            "caliber": CALIBER_REAL,
            "caliber_label": CALIBER_LABEL[CALIBER_REAL],
            "cards": 0,
            "reviewed": 0,
            "hits": 0,
            "hit_rate": None,
        },
        CALIBER_EST: {
            "caliber": CALIBER_EST,
            "caliber_label": CALIBER_LABEL[CALIBER_EST],
            "cards": 0,
            "reviewed": 0,
            "hits": 0,
            "hit_rate": None,
        },
    }
    for card in rows:
        meta = dict(card.meta or {})
        if meta.get("kind") != KIND:
            continue
        cal = str(meta.get("caliber") or "")
        if cal not in buckets:
            # Legacy cards without caliber → treat as volume_est
            cal = CALIBER_EST
        slot = buckets[cal]
        slot["cards"] += 1
        rr = card.review_result if isinstance(card.review_result, dict) else None
        if not rr or rr.get("hit") is None:
            continue
        slot["reviewed"] += 1
        if rr.get("hit") is True:
            slot["hits"] += 1

    for slot in buckets.values():
        r = int(slot["reviewed"])
        slot["hit_rate"] = round(float(slot["hits"]) / r, 4) if r else None

    return {
        "ok": True,
        "by_caliber": buckets,
        "note": "回检命中率按口径分开统计，用于比较真实大单 vs 量能估算信号质量",
    }


async def persist_divergence_cards(
    items: list[dict[str, Any]],
    *,
    trade_date: date | str | None = None,
) -> dict[str, Any]:
    from server.memory import cards as cards_mem

    td = str(trade_date or (items[0].get("trade_date") if items else ""))[:10]
    written = 0
    skipped = 0
    factory = get_session_factory()
    existing: set[str] = set()
    if td:
        async with factory() as db:
            rows = (
                await db.execute(
                    select(AnalysisCard.symbol, AnalysisCard.meta)
                    .where(AnalysisCard.created_by == "data_analyst")
                    .order_by(AnalysisCard.created_at.desc())
                    .limit(2000)
                )
            ).all()
        for sym, meta in rows:
            m = dict(meta or {})
            if m.get("kind") == KIND and str(m.get("trade_date") or "")[:10] == td:
                existing.add(normalize_symbol(str(sym or "")))

    for it in items:
        sym = normalize_symbol(str(it.get("symbol") or ""))
        if not sym:
            continue
        if sym in existing:
            skipped += 1
            continue
        label = str(it.get("direction_label") or "")
        view = str(it.get("view") or "关注")
        price_chg = float(it.get("price_chg_5d") or 0)
        net = float(it.get("net_inflow_5d") or 0)
        streak = int(it.get("streak") or 0)
        caliber = str(it.get("caliber") or CALIBER_EST)
        caliber_label = str(it.get("caliber_label") or CALIBER_LABEL.get(caliber, "量能估算"))
        narrative = str(it.get("narrative") or label)
        # Forbid 出货/派发 wording in evidence
        safe_narrative = (
            narrative.replace("出货", "结构偏弱")
            .replace("派发", "结构偏弱")
            .replace("吸筹", "结构偏强")
        )
        evidence = [
            (
                f"[{SOURCE}, {td}] 口径={caliber_label}｜{safe_narrative}；"
                f"近5日涨跌幅 {price_chg:.2f}%，近5日净额合计 {net/1e8:.2f}亿，"
                f"连续{'流入' if net > 0 else '流出'} {streak} 日。"
                f"{'※估算口径仅反映量能结构，非主力资金进出事实。' if caliber == CALIBER_EST else ''}"
            )
        ]
        conf = 0.6 if caliber == CALIBER_REAL else 0.45
        limit_state = str(it.get("limit_state") or "")
        if limit_state == "sealed":
            conf = min(conf, 0.5)
            if SEALED_DIVERGENCE_NOTE not in safe_narrative:
                safe_narrative = f"{safe_narrative}；{SEALED_DIVERGENCE_NOTE}"
            conf_note = (
                f"背离信号·{caliber_label}口径｜{SEALED_DIVERGENCE_NOTE}；"
                f"默认置信度 {conf:.2f}"
            )
        elif caliber == CALIBER_REAL:
            conf_note = (
                f"背离信号·{caliber_label}口径（消费 main_net_inflow，非 est）："
                f"证据较硬，默认置信度 {conf:.2f}"
            )
        else:
            conf_note = (
                f"背离信号·{caliber_label}口径：量能结构估算（非主力事实），"
                f"默认置信度 {conf:.2f}"
            )
        stock_name = None
        try:
            from server.market import instrument_registry as ireg

            stock_name = ireg.stock_name(sym)
        except Exception:  # noqa: BLE001
            stock_name = None
        display = f"{stock_name}({sym})" if stock_name else sym
        card = {
            "symbol": sym,
            "title": f"{display} {label}",
            "view": view,
            "evidence": evidence,
            "confidence": conf,
            "created_by": "data_analyst",
            "meta": {
                "kind": KIND,
                "direction": it.get("direction"),
                "direction_label": label,
                "severity": it.get("severity"),
                "trade_date": td,
                "price_chg_5d": price_chg,
                "net_inflow_5d": net,
                "streak": streak,
                "caliber": caliber,
                "caliber_label": caliber_label,
                "narrative": safe_narrative,
                "method_label": caliber_label,
                "caliber_split": bool(it.get("caliber_split")),
                "window": it.get("window") or "5d",
                "limit_state": limit_state or None,
                "signal_confidence": it.get("signal_confidence"),
                "name": stock_name,
                "confidence_note": conf_note,
            },
        }
        try:
            await cards_mem.save_card(card)
            written += 1
            existing.add(sym)
        except Exception as exc:  # noqa: BLE001
            logger.warning("persist divergence card %s failed: %s", sym, exc)
    return {"ok": True, "written": written, "skipped": skipped, "trade_date": td}


async def query_flow_divergence(*, days: int = 5, top_n: int = 20) -> dict[str, Any]:
    return await scan_flow_divergence(days=days, top_n=top_n)


async def run_divergence_after_job(*, trade_date: date | None = None) -> dict[str, Any]:
    scanned = await scan_flow_divergence(trade_date=trade_date, days=MIN_DAYS, top_n=50)
    items = list(scanned.get("items") or [])
    persisted = await persist_divergence_cards(items, trade_date=scanned.get("trade_date"))
    return {
        "ok": True,
        "trade_date": scanned.get("trade_date"),
        "count": len(items),
        "count_by_caliber": scanned.get("count_by_caliber"),
        "items": items[:10],
        "cards": persisted,
        "hit_stats_by_caliber": scanned.get("hit_stats_by_caliber"),
    }


def format_divergence_push_lines(items: list[dict[str, Any]], *, limit: int = 10) -> str:
    if not items:
        return ""
    lines = ["量价/量能背离（统计推断，最多10条；口径分真实源|量能估算）："]
    for it in items[:limit]:
        cal = it.get("caliber_label") or CALIBER_LABEL.get(str(it.get("caliber") or ""), "—")
        lines.append(
            f"- [{cal}] {it.get('symbol')} {it.get('direction_label')} "
            f"涨跌{float(it.get('price_chg_5d') or 0):+.1f}% / "
            f"净额{float(it.get('net_inflow_5d') or 0)/1e8:+.2f}亿 "
            f"连续{int(it.get('streak') or 0)}日"
        )
    return "\n".join(lines)
