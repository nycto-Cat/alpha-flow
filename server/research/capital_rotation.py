"""板块轮动检测：基于 capital_flows 的统计推断（非账户级资金追踪）。"""

from __future__ import annotations

from datetime import date
from itertools import combinations
from typing import Any

import pandas as pd
from sqlalchemy import select

from server.market.capital_flow import (
    EXTERNAL_KEY,
    MARKET_KEY,
    SCOPE_EXTERNAL,
    SCOPE_INDUSTRY,
    SCOPE_MARKET,
)
from server.storage.db import get_session_factory
from server.storage.models import CapitalFlow

INFERENCE_NOTE = "配对为统计推断，非账户级资金追踪"
INFERENCE_DISCLAIMER = "配对为统计推断，非账户级事实"
CORRELATION_THRESHOLD = -0.2
DEFAULT_PAIR_DAYS = 60
DEFAULT_STREAK_MIN = 3
SNAPSHOT_DAYS = frozenset({1, 3, 5, 10})


def classify_rotation_context(
    *,
    inflow_sum: float,
    outflow_abs: float,
    external_label: str | None,
) -> str:
    """轮动 | 整体入场 | 整体离场。

    规则：流入合计 / 流出合计绝对值 ∈ [0.5, 2] 且 external 非离场 → 轮动；
    全部净流出（无流入）→ 整体离场；全部净流入 → 整体入场。
    """
    label = (external_label or "").strip() or "观望"
    inflow = float(inflow_sum or 0.0)
    outflow = float(outflow_abs or 0.0)

    if inflow <= 0 and outflow > 0:
        return "整体离场"
    if outflow <= 0 and inflow > 0:
        return "整体入场"
    if inflow > 0 and outflow > 0:
        ratio = inflow / outflow
        if 0.5 <= ratio <= 2.0 and label != "离场":
            return "轮动"
        if label == "离场" or inflow < outflow * 0.5:
            return "整体离场"
        return "整体入场"
    # 全零
    if label == "离场":
        return "整体离场"
    if label == "入场":
        return "整体入场"
    return "轮动"


def pair_recent_status(a_sum: float, b_sum: float) -> str:
    """近 N 日合计：A出B进 | A进B出 | 同向。"""
    if a_sum < 0 and b_sum > 0:
        return "A出B进"
    if a_sum > 0 and b_sum < 0:
        return "A进B出"
    return "同向"


def _streak_from_end(values: list[float]) -> tuple[str | None, int]:
    """从序列末尾起算连续流入/流出天数；零打断。返回 (direction, streak)."""
    if not values:
        return None, 0
    last = float(values[-1])
    if last > 0:
        direction = "inflow"
    elif last < 0:
        direction = "outflow"
    else:
        return None, 0
    streak = 0
    for v in reversed(values):
        fv = float(v)
        if direction == "inflow" and fv > 0:
            streak += 1
        elif direction == "outflow" and fv < 0:
            streak += 1
        else:
            break
    return direction, streak


def build_snapshot_from_totals(
    totals: dict[str, float],
    *,
    days: int,
    market_net: float | None,
    external_label: str | None,
    trade_dates: list[str] | None = None,
) -> dict[str, Any]:
    items = sorted(
        ({"scope_key": k, "net_inflow": float(v)} for k, v in totals.items()),
        key=lambda x: x["net_inflow"],
        reverse=True,
    )
    top_in = [x for x in items if x["net_inflow"] > 0][:5]
    top_out = [x for x in reversed(items) if x["net_inflow"] < 0][:5]
    # Keep outflow ordered most-negative first
    top_out = sorted(top_out, key=lambda x: x["net_inflow"])

    inflow_sum = sum(x["net_inflow"] for x in items if x["net_inflow"] > 0)
    outflow_abs = abs(sum(x["net_inflow"] for x in items if x["net_inflow"] < 0))
    context = classify_rotation_context(
        inflow_sum=inflow_sum,
        outflow_abs=outflow_abs,
        external_label=external_label,
    )
    ratio = (inflow_sum / outflow_abs) if outflow_abs > 0 else None
    return {
        "ok": True,
        "mode": "snapshot",
        "days": days,
        "trade_dates": trade_dates or [],
        "top_inflow": top_in,
        "top_outflow": top_out,
        "inflow_sum": inflow_sum,
        "outflow_abs": outflow_abs,
        "inflow_outflow_ratio": ratio,
        "market_net_inflow": market_net,
        "external_label": external_label or "观望",
        "context_label": context,
        "inference": True,
        "inference_note": INFERENCE_NOTE,
        "disclaimer": INFERENCE_DISCLAIMER,
    }


def build_pairs_from_panel(
    panel: pd.DataFrame,
    *,
    top_n: int = 5,
    threshold: float = CORRELATION_THRESHOLD,
    recent_days: int = 5,
) -> dict[str, Any]:
    """panel: index=trade_date (sorted), columns=industry keys, values=net_inflow."""
    if panel is None or panel.empty or panel.shape[1] < 2:
        return {
            "ok": True,
            "mode": "pairs",
            "days": int(panel.shape[0]) if panel is not None else 0,
            "pairs": [],
            "inference": True,
            "inference_note": INFERENCE_NOTE,
            "disclaimer": INFERENCE_DISCLAIMER,
        }

    # Drop columns with too few non-null / zero variance
    clean = panel.copy()
    clean = clean.dropna(axis=1, how="all")
    cols = [c for c in clean.columns if clean[c].notna().sum() >= 5 and float(clean[c].std(skipna=True) or 0) > 0]
    clean = clean[cols]
    pairs: list[dict[str, Any]] = []
    if len(cols) >= 2:
        corr = clean.corr(method="pearson")
        for a, b in combinations(cols, 2):
            r = corr.loc[a, b]
            if pd.isna(r):
                continue
            rf = float(r)
            if rf >= threshold:
                continue
            recent = clean[[a, b]].tail(recent_days)
            a_sum = float(recent[a].sum(skipna=True))
            b_sum = float(recent[b].sum(skipna=True))
            pairs.append(
                {
                    "a": str(a),
                    "b": str(b),
                    "correlation": rf,
                    "recent_days": recent_days,
                    "a_recent_net": a_sum,
                    "b_recent_net": b_sum,
                    "recent_status": pair_recent_status(a_sum, b_sum),
                }
            )
        pairs.sort(key=lambda x: x["correlation"])
        pairs = pairs[: max(1, int(top_n))]

    return {
        "ok": True,
        "mode": "pairs",
        "days": int(clean.shape[0]),
        "industry_count": int(clean.shape[1]),
        "threshold": threshold,
        "top_n": top_n,
        "pairs": pairs,
        "inference": True,
        "inference_note": INFERENCE_NOTE,
        "disclaimer": INFERENCE_DISCLAIMER,
    }


def build_streaks_from_panel(
    panel: pd.DataFrame,
    *,
    min_streak: int = DEFAULT_STREAK_MIN,
    max_side: int = 8,
) -> dict[str, Any]:
    """Find industries with ongoing ≥min_streak day inflow/outflow streaks."""
    outflows: list[dict[str, Any]] = []
    inflows: list[dict[str, Any]] = []
    if panel is not None and not panel.empty:
        for col in panel.columns:
            series = panel[col].dropna()
            if series.empty:
                continue
            direction, streak = _streak_from_end([float(x) for x in series.tolist()])
            if direction is None or streak < min_streak:
                continue
            recent = series.tail(streak)
            item = {
                "scope_key": str(col),
                "streak": streak,
                "net_sum": float(recent.sum()),
                "direction": direction,
            }
            if direction == "outflow":
                outflows.append(item)
            else:
                inflows.append(item)

    outflows.sort(key=lambda x: (-x["streak"], x["net_sum"]))
    inflows.sort(key=lambda x: (-x["streak"], -x["net_sum"]))
    outflows = outflows[:max_side]
    inflows = inflows[:max_side]

    rotating: list[dict[str, Any]] = []
    for o in outflows:
        for i in inflows:
            rotating.append(
                {
                    "from": o["scope_key"],
                    "to": i["scope_key"],
                    "from_streak": o["streak"],
                    "to_streak": i["streak"],
                    "from_net_sum": o["net_sum"],
                    "to_net_sum": i["net_sum"],
                }
            )

    asof = None
    if panel is not None and not panel.empty:
        asof = str(panel.index.max())[:10]

    return {
        "ok": True,
        "mode": "streaks",
        "min_streak": min_streak,
        "data_asof": asof,
        "outflows": outflows,
        "inflows": inflows,
        "rotating": rotating,
        "inference": True,
        "inference_note": INFERENCE_NOTE,
        "disclaimer": INFERENCE_DISCLAIMER,
    }


async def _recent_trade_dates(scope: str, n: int) -> list[date]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CapitalFlow.trade_date)
                .where(CapitalFlow.scope == scope)
                .distinct()
                .order_by(CapitalFlow.trade_date.desc())
                .limit(max(1, n))
            )
        ).all()
    return sorted(r[0] for r in rows)


async def _load_industry_panel(dates: list[date]) -> pd.DataFrame:
    if not dates:
        return pd.DataFrame()
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    CapitalFlow.trade_date,
                    CapitalFlow.scope_key,
                    CapitalFlow.net_inflow,
                ).where(
                    CapitalFlow.scope == SCOPE_INDUSTRY,
                    CapitalFlow.trade_date.in_(dates),
                )
            )
        ).all()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(
        [{"trade_date": r.trade_date, "scope_key": r.scope_key, "net_inflow": float(r.net_inflow)} for r in rows]
    )
    panel = df.pivot_table(
        index="trade_date",
        columns="scope_key",
        values="net_inflow",
        aggfunc="sum",
    ).sort_index()
    return panel


async def _latest_market_external(asof: date | None) -> tuple[float | None, str | None]:
    if asof is None:
        return None, None
    factory = get_session_factory()
    async with factory() as db:
        market = (
            await db.execute(
                select(CapitalFlow).where(
                    CapitalFlow.scope == SCOPE_MARKET,
                    CapitalFlow.scope_key == MARKET_KEY,
                    CapitalFlow.trade_date == asof,
                )
            )
        ).scalar_one_or_none()
        external = (
            await db.execute(
                select(CapitalFlow).where(
                    CapitalFlow.scope == SCOPE_EXTERNAL,
                    CapitalFlow.scope_key == EXTERNAL_KEY,
                    CapitalFlow.trade_date == asof,
                )
            )
        ).scalar_one_or_none()
    market_net = float(market.net_inflow) if market else None
    label = None
    if external is not None:
        label = str((external.meta or {}).get("label") or "观望")
    return market_net, label


async def rotation_snapshot(*, days: int = 1) -> dict[str, Any]:
    days = int(days or 1)
    if days not in SNAPSHOT_DAYS:
        days = 1
    dates = await _recent_trade_dates(SCOPE_INDUSTRY, days)
    if not dates:
        return {
            "ok": True,
            "mode": "snapshot",
            "days": days,
            "top_inflow": [],
            "top_outflow": [],
            "context_label": "轮动",
            "inference": True,
            "inference_note": INFERENCE_NOTE,
            "disclaimer": INFERENCE_DISCLAIMER,
            "note": "暂无行业资金流数据",
        }
    panel = await _load_industry_panel(dates)
    totals = {str(c): float(panel[c].sum(skipna=True)) for c in panel.columns} if not panel.empty else {}
    asof = dates[-1]
    market_net, ext_label = await _latest_market_external(asof)
    return build_snapshot_from_totals(
        totals,
        days=days,
        market_net=market_net,
        external_label=ext_label,
        trade_dates=[d.isoformat() for d in dates],
    )


async def rotation_pairs(*, days: int = DEFAULT_PAIR_DAYS, top_n: int = 5) -> dict[str, Any]:
    days = max(10, min(int(days or DEFAULT_PAIR_DAYS), 250))
    top_n = max(1, min(int(top_n or 5), 20))
    dates = await _recent_trade_dates(SCOPE_INDUSTRY, days)
    panel = await _load_industry_panel(dates)
    result = build_pairs_from_panel(panel, top_n=top_n)
    result["requested_days"] = days
    result["trade_dates"] = [d.isoformat() for d in dates]
    if dates:
        result["data_asof"] = dates[-1].isoformat()
    return result


async def rotation_streaks(*, min_streak: int = DEFAULT_STREAK_MIN) -> dict[str, Any]:
    min_streak = max(2, min(int(min_streak or DEFAULT_STREAK_MIN), 30))
    # Need enough history to measure streaks
    dates = await _recent_trade_dates(SCOPE_INDUSTRY, max(min_streak + 5, 20))
    panel = await _load_industry_panel(dates)
    return build_streaks_from_panel(panel, min_streak=min_streak)


async def capital_rotation(
    mode: str = "snapshot",
    *,
    days: int | None = None,
    top_n: int = 5,
) -> dict[str, Any]:
    mode = (mode or "snapshot").strip().lower()
    if mode == "snapshot":
        return await rotation_snapshot(days=int(days or 1))
    if mode == "pairs":
        return await rotation_pairs(days=int(days or DEFAULT_PAIR_DAYS), top_n=top_n)
    if mode == "streaks":
        return await rotation_streaks()
    return {
        "ok": False,
        "error": f"mode must be snapshot|pairs|streaks, got {mode}",
        "inference": True,
        "inference_note": INFERENCE_NOTE,
        "disclaimer": INFERENCE_DISCLAIMER,
    }
