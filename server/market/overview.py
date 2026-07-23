"""Stock panorama overview aggregation (/api/stocks/{symbol}/overview)."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, run_tool
from server.market import snapshots as snap
from server.memory import cards as cards_mem
from server.memory import graph as kg
from server.research import cases as case_svc

logger = logging.getLogger(__name__)
TOOL_TIMEOUT_S = 15.0
TOTAL_BUDGET_S = 28.0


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
    # News graceful degrade: empty items + summary, still ok for UI
    if tr.summary and "暂不可用" in str(tr.summary) and isinstance(data, dict) and data.get("degraded"):
        return {
            "ok": True,
            "error": None,
            "data": data,
            "summary": tr.summary,
            "source": tr.source,
            "data_asof": tr.data_asof.isoformat() if tr.data_asof else None,
            "degraded": True,
        }
    return {
        "ok": err is None,
        "error": err,
        "data": data,
        "summary": tr.summary,
        "source": tr.source,
        "data_asof": tr.data_asof.isoformat() if tr.data_asof else None,
    }


def _timeout_result(name: str) -> ToolResult:
    return ToolResult(
        data={"error": f"{name} timed out after {TOOL_TIMEOUT_S:.0f}s", "ok": False},
        summary=f"{name} 超时（>{TOOL_TIMEOUT_S:.0f}s）",
        source=f"timeout.{name}",
        data_asof=datetime.now(timezone.utc),
    )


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
    period = str(data.get("period") or base.get("period") or "day").lower()
    if period in {"minute", "minute5d"}:
        # Intraday — no MA/MACD overlay; preserve prev_close / avg for MinuteChart
        base["indicators"] = {
            "ok": False,
            "skipped": True,
            "reason": "minute_chart",
            "source": base.get("source"),
            "data_asof": base.get("data_asof"),
        }
        return base
    if not bars:
        base["indicators"] = {"ok": False, "error": base.get("error") or "no bars"}
        return base

    closes = [float(b["close"]) for b in bars]
    highs = [float(b.get("high") or b["close"]) for b in bars]
    lows = [float(b.get("low") or b["close"]) for b in bars]
    dates = [str(b.get("date") or "")[:10] for b in bars]

    ma5 = [_ma_at(closes, i, 5) for i in range(len(closes))]
    ma10 = [_ma_at(closes, i, 10) for i in range(len(closes))]
    ma20 = [_ma_at(closes, i, 20) for i in range(len(closes))]

    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    dif = [a - b for a, b in zip(ema12, ema26, strict=True)]
    dea = _ema(dif, 9)
    hist = [2 * (a - b) for a, b in zip(dif, dea, strict=True)]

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

    # RSI(6/12/24)
    def _rsi_series(period: int) -> list[float | None]:
        out: list[float | None] = [None] * len(closes)
        if len(closes) < period + 1:
            return out
        gains = [0.0]
        losses = [0.0]
        for i in range(1, len(closes)):
            dlt = closes[i] - closes[i - 1]
            gains.append(max(dlt, 0.0))
            losses.append(max(-dlt, 0.0))
        ag = sum(gains[1 : period + 1]) / period
        al = sum(losses[1 : period + 1]) / period
        out[period] = round(100 - 100 / (1 + (ag / al if al else 1e9)), 4)
        for i in range(period + 1, len(closes)):
            ag = (ag * (period - 1) + gains[i]) / period
            al = (al * (period - 1) + losses[i]) / period
            out[i] = round(100 - 100 / (1 + (ag / al if al else 1e9)), 4)
        return out

    rsi6 = _rsi_series(6)
    rsi12 = _rsi_series(12)
    rsi24 = _rsi_series(24)

    # CCI(14)
    cci: list[float | None] = [None] * len(closes)
    cci_n = 14
    for i in range(len(closes)):
        if i < cci_n - 1:
            continue
        tp = [(highs[j] + lows[j] + closes[j]) / 3 for j in range(i + 1 - cci_n, i + 1)]
        sma = sum(tp) / cci_n
        md = sum(abs(x - sma) for x in tp) / cci_n
        cci[i] = round((tp[-1] - sma) / (0.015 * md) if md else 0.0, 4)

    # MOM(10)
    mom: list[float | None] = [None] * len(closes)
    mom_n = 10
    for i in range(len(closes)):
        if i >= mom_n:
            mom[i] = round(closes[i] - closes[i - mom_n], 4)

    # Williams %R WMSR(10) and WMSR(6)
    def _wmsr(period: int) -> list[float | None]:
        out: list[float | None] = [None] * len(closes)
        for i in range(len(closes)):
            if i < period - 1:
                continue
            hi = max(highs[i + 1 - period : i + 1])
            lo = min(lows[i + 1 - period : i + 1])
            out[i] = round(-100 * (hi - closes[i]) / (hi - lo) if hi != lo else -50.0, 4)
        return out

    wmsr10 = _wmsr(10)
    wmsr6 = _wmsr(6)

    # KST (Know Sure Thing) — ROC SMA combo
    def _roc(period: int) -> list[float | None]:
        out: list[float | None] = [None] * len(closes)
        for i in range(len(closes)):
            if i >= period and closes[i - period]:
                out[i] = (closes[i] / closes[i - period] - 1.0) * 100
        return out

    def _sma_of(series: list[float | None], window: int) -> list[float | None]:
        out: list[float | None] = [None] * len(series)
        for i in range(len(series)):
            if i + 1 < window:
                continue
            seg = series[i + 1 - window : i + 1]
            if any(x is None for x in seg):
                continue
            out[i] = sum(float(x) for x in seg) / window  # type: ignore[arg-type]
        return out

    rc1 = _sma_of(_roc(10), 10)
    rc2 = _sma_of(_roc(15), 10)
    rc3 = _sma_of(_roc(20), 10)
    rc4 = _sma_of(_roc(30), 15)
    kst: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if None in (rc1[i], rc2[i], rc3[i], rc4[i]):
            continue
        kst[i] = round(
            float(rc1[i]) + 2 * float(rc2[i]) + 3 * float(rc3[i]) + 4 * float(rc4[i]),  # type: ignore[arg-type]
            4,
        )
    kst_signal = _sma_of(kst, 9)

    data["ma5"] = [None if v is None else round(v, 4) for v in ma5]
    data["ma10"] = [None if v is None else round(v, 4) for v in ma10]
    data["ma20"] = [None if v is None else round(v, 4) for v in ma20]
    base["data"] = data
    k_src = base.get("source") or "akshare.kline"
    base["indicators"] = {
        "ok": True,
        "source": k_src,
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
            "latest": {"k": k_vals[-1], "d": d_vals[-1], "j": j_vals[-1]},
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
        "rsi": {
            "rsi6": rsi6,
            "rsi12": rsi12,
            "rsi24": rsi24,
            "latest": {"rsi6": rsi6[-1], "rsi12": rsi12[-1], "rsi24": rsi24[-1]},
        },
        "cci": {"values": cci, "latest": {"cci": cci[-1]}},
        "mom": {"values": mom, "latest": {"mom": mom[-1]}},
        "wmsr": {
            "wmsr10": wmsr10,
            "wmsr6": wmsr6,
            "latest": {"wmsr10": wmsr10[-1], "wmsr6": wmsr6[-1]},
        },
        "kst": {
            "kst": kst,
            "signal": kst_signal,
            "latest": {"kst": kst[-1], "signal": kst_signal[-1]},
        },
    }
    return base


def _point_from_series(
    series: dict[str, Any] | None,
    key: str,
    *,
    fallback_source: str,
) -> dict[str, Any]:
    if not series or not series.get("ok"):
        return {
            "ok": False,
            "error": (series or {}).get("error") or "no indicator series",
            "data": None,
            "summary": None,
            "source": fallback_source,
            "data_asof": None,
        }
    block = series.get(key) or {}
    latest = block.get("latest") or {}
    return {
        "ok": True,
        "error": None,
        "data": latest,
        "summary": None,
        "source": series.get("source") or fallback_source,
        "data_asof": series.get("data_asof"),
    }


async def build_overview(
    symbol: str,
    *,
    kline_source: str = "live",
    kline_period: str = "day",
) -> dict[str, Any]:
    sym = (symbol or "").strip().upper()
    digits = "".join(c for c in sym if c.isdigit())
    if len(digits) >= 6:
        sym = digits[-6:].zfill(6)

    t0 = time.monotonic()
    kline_mode = (kline_source or "live").strip().lower()
    if kline_mode in {"qlib", "local", "qlib_local"}:
        kline_mode = "qlib"
    else:
        kline_mode = "live"
    period = (kline_period or "day").strip().lower() or "day"

    async def _t(name: str, args: dict[str, Any]) -> ToolResult:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_run, name, args),
                timeout=TOOL_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            return _timeout_result(name)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                data={"error": str(exc), "ok": False},
                summary=f"{name} failed: {exc}",
                source=f"error.{name}",
                data_asof=datetime.now(timezone.utc),
            )

    # Quote / kline / financials / news / announcements in parallel
    quote_f = asyncio.create_task(_t("query_quote", {"symbol": sym}))
    fin_f = asyncio.create_task(_t("query_financials", {"symbol": sym}))
    news_f = asyncio.create_task(_t("query_news", {"symbol": sym, "limit": 15, "skip_ingest": True}))
    ann_f = asyncio.create_task(_t("query_announcements", {"symbol": sym, "days": 30}))
    sched_f = asyncio.create_task(_t("query_disclosure_schedule", {"symbol": sym}))

    kline_tr: ToolResult
    if kline_mode == "qlib":

        def _qlib_kline() -> ToolResult:
            from server.market.qlib_pipeline import query_kline_from_qlib

            try:
                payload = query_kline_from_qlib(sym)
                bars = payload.get("bars") or []
                return ToolResult(
                    data={"bars": bars, "symbol": sym, "mode": "qlib"},
                    summary=f"{sym} qlib 本地 K 线 {len(bars)} 根（{payload.get('source_label') or '本地'}）",
                    source=str(payload.get("source") or "plugin.qlib_bridge.local"),
                    data_asof=payload.get("data_asof"),
                )
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    data={"error": str(exc), "ok": False, "bars": []},
                    summary=f"qlib 本地 K 线失败: {exc}",
                    source="plugin.qlib_bridge.local",
                    data_asof=None,
                )

        kline_f = asyncio.create_task(
            asyncio.wait_for(asyncio.to_thread(_qlib_kline), timeout=TOOL_TIMEOUT_S)
        )
    else:
        kline_f = asyncio.create_task(_t("query_kline", {"symbol": sym, "period": period}))

    remaining = max(0.5, TOTAL_BUDGET_S - (time.monotonic() - t0))
    done, pending = await asyncio.wait(
        {quote_f, kline_f, fin_f, news_f, ann_f, sched_f},
        timeout=remaining,
    )
    for p in pending:
        p.cancel()
        try:
            await p
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    def _take(task: asyncio.Task, name: str) -> ToolResult:
        if task in done and not task.cancelled():
            try:
                return task.result()
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    data={"error": str(exc), "ok": False},
                    summary=str(exc),
                    source=f"error.{name}",
                    data_asof=datetime.now(timezone.utc),
                )
        return _timeout_result(name)

    quote_tr = _take(quote_f, "query_quote")
    try:
        if kline_mode == "qlib" and kline_f in done and not kline_f.cancelled():
            kline_tr = kline_f.result()
        else:
            kline_tr = _take(kline_f, "query_kline")
    except Exception as exc:  # noqa: BLE001
        kline_tr = ToolResult(
            data={"error": str(exc), "bars": []},
            summary=str(exc),
            source="plugin.qlib_bridge.local",
            data_asof=None,
        )
    fin_tr = _take(fin_f, "query_financials")
    news_tr = _take(news_f, "query_news")
    ann_tr = _take(ann_f, "query_announcements")
    sched_tr = _take(sched_f, "query_disclosure_schedule")

    quote = _wrap(quote_tr, fallback_source="akshare.quote")
    kline = _enrich_kline(kline_tr)
    kline["kline_source"] = kline_mode
    kline["period"] = period
    financials = _wrap(fin_tr, fallback_source="akshare.financials")
    news = _wrap(news_tr, fallback_source="akshare.news.em")
    announcements = _wrap(ann_tr, fallback_source="cninfo.hisAnnouncement")
    disclosure = _wrap(sched_tr, fallback_source="disclosure.schedule")
    series = kline.get("indicators") if isinstance(kline.get("indicators"), dict) else None

    # Snapshot fallback for header quote / PE·PB (best-effort; never block overview)
    snap_row = None
    try:
        snap_row = await snap.get_snapshot(sym)
    except Exception as exc:  # noqa: BLE001
        logger.warning("overview snapshot lookup skipped: %s", exc)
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

    try:
        card_items = await cards_mem.list_cards(symbol=sym, limit=20)
        cards_err = None
    except Exception as exc:  # noqa: BLE001
        card_items = []
        cards_err = str(exc)

    try:
        cases_payload = await case_svc.list_cases(symbol=sym, limit=20)
        case_items = cases_payload.get("items") or cases_payload.get("cases") or []
        cases_err = None
    except Exception as exc:  # noqa: BLE001
        case_items = []
        cases_err = str(exc)

    name = None
    if isinstance(quote.get("data"), dict):
        name = quote["data"].get("name")
    if not name and snap_row:
        name = snap_row.get("name")
    industry = None
    if snap_row:
        industry = snap_row.get("industry") or None
    if not industry and isinstance(quote.get("data"), dict):
        industry = quote["data"].get("industry")

    graph_nodes: list[dict[str, Any]] = []
    graph_edges: list[dict[str, Any]] = []
    graph_err = None
    # Structural industry edge from snapshot; do not dump global overview on miss
    try:
        kg.ensure_stock_graph(sym, name=str(name) if name else None, industry=str(industry) if industry else None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ensure_stock_graph soft-fail: %s", exc)
    # Stock-page graph = 行业/供应链 only (not MENTIONED_IN co-occurrence noise)
    structural_rels = ["BELONGS_TO", "SUPPLIES", "HOLDS"]
    try:
        nb = kg.neighborhood(f"公司_{sym}", rel_filter=structural_rels, limit=40)
        graph_nodes = list(nb.get("nodes") or [])
        graph_edges = list(nb.get("edges") or [])
        # Drop the seed company itself from badge list if alone
        if len(graph_nodes) == 1 and not graph_edges:
            graph_nodes = []
    except Exception as exc:  # noqa: BLE001
        graph_err = str(exc)

    news_items = []
    if isinstance(news.get("data"), dict):
        news_items = list(news["data"].get("items") or [])

    ann_items = []
    if isinstance(announcements.get("data"), dict):
        ann_items = list(announcements["data"].get("items") or [])
    # Soft-fail: never block overview
    if announcements.get("source") == "announcement.unavailable" or announcements.get("ok") is False:
        announcements = {
            **announcements,
            "ok": False,
            "unavailable_hint": announcements.get("summary")
            or announcements.get("error")
            or "公告源暂不可用",
            "items": [],
        }
    else:
        announcements = {**announcements, "items": ann_items, "ok": True}

    disclosure_items = []
    if isinstance(disclosure.get("data"), dict):
        disclosure_items = list(disclosure["data"].get("items") or [])
    if disclosure.get("source") == "disclosure.unavailable" or (
        isinstance(disclosure.get("data"), dict) and disclosure["data"].get("unavailable")
    ):
        disclosure = {
            **disclosure,
            "ok": False,
            "items": [],
            "unavailable_hint": disclosure.get("summary")
            or "披露预约暂不可用（巨潮业绩预告与预约接口均失败）",
        }
    else:
        disclosure = {**disclosure, "items": disclosure_items, "ok": True}

    classification: dict[str, Any] = {"boards": [], "tags": [], "industry": industry}
    try:
        from server.market import boards as board_svc
        from server.market import tags as tag_svc

        classification["boards"] = await board_svc.boards_for_symbol(sym)
        classification["tags"] = await tag_svc.tags_for_symbol(sym)
    except Exception as cexc:  # noqa: BLE001
        logger.info("classification soft-fail: %s", cexc)

    return {
        "symbol": sym,
        "name": name,
        "quote": quote,
        "classification": classification,
        "kline": kline,
        "indicators": {
            "ok": bool((series or {}).get("ok")),
            "series": series,
            "macd_point": _point_from_series(series, "macd", fallback_source="kline.macd"),
            "kdj_point": _point_from_series(series, "kdj", fallback_source="kline.kdj"),
            "bollinger_point": _point_from_series(
                series, "bollinger", fallback_source="kline.bollinger"
            ),
            "rsi_point": _point_from_series(series, "rsi", fallback_source="kline.rsi"),
            "cci_point": _point_from_series(series, "cci", fallback_source="kline.cci"),
            "mom_point": _point_from_series(series, "mom", fallback_source="kline.mom"),
            "wmsr_point": _point_from_series(series, "wmsr", fallback_source="kline.wmsr"),
            "kst_point": _point_from_series(series, "kst", fallback_source="kline.kst"),
            "unavailable_hint": None
            if (series or {}).get("ok")
            else (kline.get("error") or "指标依赖 K 线；K 线未就绪"),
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
            "rel_filter": ["BELONGS_TO", "SUPPLIES", "HOLDS"],
            "industry": industry,
            "data_asof": datetime.now(timezone.utc).isoformat(),
            "unavailable_hint": (
                None
                if graph_nodes
                else (
                    f"已写入所属行业「{industry}」，暂无其它供应链边"
                    if industry
                    else "图谱暂无该标的行业/供应链关联（非全库随机节点）"
                )
            ),
        },
        "news": {
            **news,
            "items": news_items,
        },
        "announcements": announcements,
        "disclosure_schedule": disclosure,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_s": round(time.monotonic() - t0, 2),
    }
