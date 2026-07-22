"""Stock panorama overview aggregation (/api/stocks/{symbol}/overview)."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, run_tool
from server.market import snapshots as snap
from server.memory import cards as cards_mem
from server.memory import graph as kg
from server.research import cases as case_svc


def _wrap(tr: ToolResult | None, *, fallback_source: str) -> dict[str, Any]:
    if tr is None:
        return {
            "ok": False,
            "error": "unavailable",
            "data": None,
            "summary": None,
            "source": fallback_source,
            "data_asof": None,
        }
    data = tr.data if isinstance(tr.data, dict) else {"value": tr.data}
    err = data.get("error") if isinstance(data, dict) else None
    return {
        "ok": err is None,
        "error": err,
        "data": data,
        "summary": tr.summary,
        "source": tr.source,
        "data_asof": tr.data_asof.isoformat() if tr.data_asof else None,
    }


def _run(name: str, args: dict[str, Any]) -> ToolResult:
    return run_tool(name, args)


def _ema(series: list[float], span: int) -> list[float]:
    if not series:
        return []
    alpha = 2 / (span + 1)
    out = [series[0]]
    for x in series[1:]:
        out.append(alpha * x + (1 - alpha) * out[-1])
    return out


def _ma_at(closes: list[float], i: int, window: int) -> float | None:
    if i + 1 < window:
        return None
    seg = closes[i + 1 - window : i + 1]
    return sum(seg) / window


def _enrich_kline(kline_tr: ToolResult) -> dict[str, Any]:
    """Attach MA5/10/20 and MACD/KDJ/BOLL series for charts from daily bars."""
    base = _wrap(kline_tr, fallback_source="akshare.kline")
    data = dict(base.get("data") or {})
    bars = list(data.get("bars") or [])
    if not bars:
        base["indicators"] = {"ok": False, "error": "no bars"}
        return base

    closes = [float(b["close"]) for b in bars]
    highs = [float(b.get("high") or b["close"]) for b in bars]
    lows = [float(b.get("low") or b["close"]) for b in bars]
    dates = [str(b.get("date") or "")[:10] for b in bars]

    ma5 = [_ma_at(closes, i, 5) for i in range(len(closes))]
    ma10 = [_ma_at(closes, i, 10) for i in range(len(closes))]
    ma20 = [_ma_at(closes, i, 20) for i in range(len(closes))]

    # MACD series
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    dif = [a - b for a, b in zip(ema12, ema26, strict=True)]
    dea = _ema(dif, 9)
    hist = [2 * (a - b) for a, b in zip(dif, dea, strict=True)]

    # KDJ series (true H/L)
    k_vals: list[float | None] = [None] * len(closes)
    d_vals: list[float | None] = [None] * len(closes)
    j_vals: list[float | None] = [None] * len(closes)
    k, d = 50.0, 50.0
    n = 9
    for i in range(len(closes)):
        if i < n - 1:
            continue
        lo = min(lows[i - n + 1 : i + 1])
        hi = max(highs[i - n + 1 : i + 1])
        rsv = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100
        k = (2 * k + rsv) / 3
        d = (2 * d + k) / 3
        j = 3 * k - 2 * d
        k_vals[i], d_vals[i], j_vals[i] = round(k, 4), round(d, 4), round(j, 4)

    # Bollinger mid/upper/lower
    mid: list[float | None] = [None] * len(closes)
    upper: list[float | None] = [None] * len(closes)
    lower: list[float | None] = [None] * len(closes)
    w, num_std = 20, 2.0
    for i in range(len(closes)):
        m = _ma_at(closes, i, w)
        if m is None:
            continue
        seg = closes[i + 1 - w : i + 1]
        var = sum((x - m) ** 2 for x in seg) / w
        std = math.sqrt(var)
        mid[i] = round(m, 4)
        upper[i] = round(m + num_std * std, 4)
        lower[i] = round(m - num_std * std, 4)

    data["ma5"] = [None if v is None else round(v, 4) for v in ma5]
    data["ma10"] = [None if v is None else round(v, 4) for v in ma10]
    data["ma20"] = [None if v is None else round(v, 4) for v in ma20]
    base["data"] = data
    base["indicators"] = {
        "ok": True,
        "source": "plugin.tech_indicators.series",
        "data_asof": base.get("data_asof"),
        "dates": dates,
        "macd": {
            "dif": [round(x, 4) for x in dif],
            "dea": [round(x, 4) for x in dea],
            "hist": [round(x, 4) for x in hist],
            "latest": {
                "dif": round(dif[-1], 4),
                "dea": round(dea[-1], 4),
                "hist": round(hist[-1], 4),
            },
        },
        "kdj": {
            "k": k_vals,
            "d": d_vals,
            "j": j_vals,
            "latest": {
                "k": k_vals[-1],
                "d": d_vals[-1],
                "j": j_vals[-1],
            },
        },
        "bollinger": {
            "mid": mid,
            "upper": upper,
            "lower": lower,
            "latest": {
                "mid": mid[-1],
                "upper": upper[-1],
                "lower": lower[-1],
                "last": round(closes[-1], 4),
            },
        },
    }
    return base


async def build_overview(symbol: str) -> dict[str, Any]:
    sym = (symbol or "").strip().upper()
    # Normalize digits
    digits = "".join(c for c in sym if c.isdigit())
    if len(digits) >= 6:
        sym = digits[-6:].zfill(6)

    # Parallel tool pulls (sync tools → threads)
    async def _t(name: str, args: dict[str, Any]) -> ToolResult:
        return await asyncio.to_thread(_run, name, args)

    quote_f = asyncio.create_task(_t("query_quote", {"symbol": sym}))
    kline_f = asyncio.create_task(_t("query_kline", {"symbol": sym}))
    fin_f = asyncio.create_task(_t("query_financials", {"symbol": sym}))
    news_f = asyncio.create_task(_t("query_news", {"symbol": sym, "limit": 15}))
    # Point indicators (for table badges) — series come from kline enrich
    macd_f = asyncio.create_task(_t("calc_macd", {"symbol": sym}))
    kdj_f = asyncio.create_task(_t("calc_kdj", {"symbol": sym}))
    boll_f = asyncio.create_task(_t("calc_bollinger", {"symbol": sym}))

    quote_tr, kline_tr, fin_tr, news_tr, macd_tr, kdj_tr, boll_tr = await asyncio.gather(
        quote_f, kline_f, fin_f, news_f, macd_f, kdj_f, boll_f
    )

    quote = _wrap(quote_tr, fallback_source="akshare.quote")
    kline = _enrich_kline(kline_tr)
    financials = _wrap(fin_tr, fallback_source="akshare.financials")
    news = _wrap(news_tr, fallback_source="akshare.news")

    # Snapshot fallback for header quote / PE·PB when live tools flake
    snap_row = await snap.get_snapshot(sym)
    if snap_row and (not quote.get("ok") or not (quote.get("data") or {}).get("last")):
        quote = {
            "ok": True,
            "error": None,
            "data": {
                "symbol": snap_row.get("symbol"),
                "name": snap_row.get("name"),
                "last": snap_row.get("latest"),
                "change_pct": snap_row.get("change_pct"),
                "volume": snap_row.get("volume"),
                "pe": snap_row.get("pe"),
                "pb": snap_row.get("pb"),
                "industry": snap_row.get("industry"),
            },
            "summary": f"{snap_row.get('name') or sym} 快照行情",
            "source": f"{snap_row.get('source') or 'akshare.spot_em'}.snapshot",
            "data_asof": snap_row.get("snapshot_time"),
        }
    if snap_row and isinstance(financials.get("data"), dict):
        fd = dict(financials["data"])
        changed = False
        for k in ("pe", "pb"):
            if fd.get(k) is None and snap_row.get(k) is not None:
                fd[k] = snap_row[k]
                changed = True
        if changed:
            financials = {**financials, "data": fd, "ok": True}

    # Memory / research side channels
    try:
        card_items = await cards_mem.list_cards(symbol=sym, limit=20)
    except Exception as exc:  # noqa: BLE001
        card_items = []
        cards_err = str(exc)
    else:
        cards_err = None

    try:
        cases_payload = await case_svc.list_cases(symbol=sym, limit=20)
        case_items = cases_payload.get("items") or cases_payload.get("cases") or []
        if isinstance(cases_payload, dict) and "items" not in cases_payload and isinstance(
            cases_payload.get("count"), int
        ):
            case_items = cases_payload.get("items") or []
    except Exception as exc:  # noqa: BLE001
        case_items = []
        cases_err = str(exc)
    else:
        cases_err = None

    # Graph: try company node naming conventions
    name = None
    if isinstance(quote.get("data"), dict):
        name = quote["data"].get("name")
    graph_nodes: list[dict[str, Any]] = []
    graph_edges: list[dict[str, Any]] = []
    graph_err = None
    for q in (f"公司_{sym}", name or "", sym):
        if not q:
            continue
        try:
            nb = kg.neighborhood(str(q), limit=40)
            nodes = nb.get("nodes") or []
            edges = nb.get("edges") or []
            if nodes:
                graph_nodes, graph_edges = nodes, edges
                break
        except Exception as exc:  # noqa: BLE001
            graph_err = str(exc)

    news_items = []
    if isinstance(news.get("data"), dict):
        news_items = list(news["data"].get("items") or [])

    return {
        "symbol": sym,
        "name": name,
        "quote": quote,
        "kline": kline,
        "indicators": {
            "ok": bool((kline.get("indicators") or {}).get("ok")),
            "series": kline.get("indicators"),
            "macd_point": _wrap(macd_tr, fallback_source="plugin.tech_indicators.calc_macd"),
            "kdj_point": _wrap(kdj_tr, fallback_source="plugin.tech_indicators.calc_kdj"),
            "bollinger_point": _wrap(
                boll_tr, fallback_source="plugin.tech_indicators.calc_bollinger"
            ),
            "unavailable_hint": None
            if (kline.get("indicators") or {}).get("ok")
            else "指标依赖 K 线；K 线未接入时显示「数据源待接入」",
        },
        "financials": financials,
        "cards": {
            "ok": cards_err is None,
            "error": cards_err,
            "items": card_items,
            "source": "memory.analysis_cards",
            "data_asof": datetime.now(timezone.utc).isoformat(),
        },
        "cases": {
            "ok": cases_err is None,
            "error": cases_err,
            "items": case_items,
            "source": "research.selection_cases",
            "data_asof": datetime.now(timezone.utc).isoformat(),
        },
        "graph": {
            "ok": bool(graph_nodes) and graph_err is None,
            "error": graph_err if not graph_nodes else None,
            "nodes": graph_nodes,
            "edges": graph_edges,
            "source": "neo4j.neighborhood",
            "data_asof": datetime.now(timezone.utc).isoformat(),
            "unavailable_hint": "图谱暂无该标的关联实体" if not graph_nodes else None,
        },
        "news": {
            **news,
            "items": news_items,
        },
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
