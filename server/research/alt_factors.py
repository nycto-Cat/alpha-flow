"""Alternative factor families built from platform-native data.

Families:
  - sentiment_momentum: news KB sentiment N-day change
  - announcement_shock: major CNINFO/announcement intensity
  - graph_heat: news-graph / KB mention heat change
  - money_flow: main-force net inflow ratio (Sina/EM)
  - flow_price_corr / net_inflow_ratio / inflow_streak / main_net_ratio:
      PG capital_flows (source=capital_flows.pg; coexists with sina.money_flow)

Expressions: Alt.SentimentMomentum(N) / Alt.AnnouncementShock(N) /
             Alt.GraphHeat(N) / Alt.MoneyFlow(N) /
             Alt.FlowPriceCorr(N) / Alt.NetInflowRatio(N) /
             Alt.InflowStreak(N) / Alt.MainNetRatio(N)
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select

from server.market.money_flow import fetch_money_flow
from server.market.symbol_sources import normalize_symbol
from server.research.capital_flow_factors import factor_series_for_family
from server.storage.db import get_session_factory
from server.storage.models import KnowledgeItem

logger = logging.getLogger(__name__)

ORIGIN_ALT = "alt_data"

ALT_FAMILIES: dict[str, dict[str, Any]] = {
    "sentiment_momentum": {
        "op": "SentimentMomentum",
        "label": "舆情情感动量",
        "source": "knowledge.news",
        "windows": [3, 5, 10, 20],
        "hypothesis": "个股新闻知识库情感分的短期变化率，捕捉舆情加速/恶化对收益的领先效应",
    },
    "announcement_shock": {
        "op": "AnnouncementShock",
        "label": "公告冲击",
        "source": "cninfo.announcement",
        "windows": [3, 5, 10, 20],
        "hypothesis": "重大公告后的信息冲击强度（近 N 日重大公告密度），刻画事件驱动漂移",
    },
    "graph_heat": {
        "op": "GraphHeat",
        "label": "图谱关联热度",
        "source": "neo4j+knowledge",
        "windows": [5, 10, 20, 30],
        "hypothesis": "新闻图谱/知识库提及热度的变化率，反映市场注意力迁移",
    },
    "money_flow": {
        "op": "MoneyFlow",
        "label": "主力资金净流入占比",
        "source": "sina.money_flow",
        "windows": [1, 3, 5, 10],
        "hypothesis": "主力资金净流入占比的短期均值，刻画聪明钱方向",
    },
    # --- capital_flows.pg family (coexists with sina.money_flow) ---
    "flow_price_corr": {
        "op": "FlowPriceCorr",
        "label": "量价资金背离度",
        "source": "capital_flows.pg",
        "windows": [5, 10, 20],
        "reverse": True,
        "expected_sign": -1,
        "hypothesis": (
            "近N日涨跌幅与净流入的Pearson相关：越负越背离、正值大=价资同向健康。"
            "反向因子（预期IC为负才有选股意义）：背离放大预示趋势衰竭，用于反向预警而非正向选股；"
            "评估按|IC|/|ICIR|判定。"
        ),
    },
    "net_inflow_ratio": {
        "op": "NetInflowRatio",
        "label": "净流入成交占比",
        "source": "capital_flows.pg",
        "windows": [5, 10, 20],
        "hypothesis": "区间净流入合计÷区间成交额合计，平滑绝对金额规模差异，刻画资金相对强度",
    },
    "inflow_streak": {
        "op": "InflowStreak",
        "label": "连续流入强度",
        "source": "capital_flows.pg",
        "windows": [5, 10],
        "hypothesis": "连续净流入天数×日均净流入占比，复合刻画方向持续性与强度",
    },
    "main_net_ratio": {
        "op": "MainNetRatio",
        "label": "主力净占比",
        "source": "capital_flows.pg",
        "windows": [3, 5, 10],
        "hypothesis": (
            "真实源 main_net_inflow÷成交额 的滚动均值；真实源缺失记空、禁止用估算冒充主力"
        ),
    },
}

_ALT_EXPR = re.compile(
    r"^Alt\.(SentimentMomentum|AnnouncementShock|GraphHeat|MoneyFlow|"
    r"FlowPriceCorr|NetInflowRatio|InflowStreak|MainNetRatio)\(\s*(\d+)\s*\)$",
    re.I,
)

_CF_FAMILIES = frozenset(
    {"flow_price_corr", "net_inflow_ratio", "inflow_streak", "main_net_ratio"}
)

_POS = (
    "利好", "上调", "增长", "超预期", "突破", "买入", "看好", "盈利", "中标",
    "回购", "增持", "高增", "提振", "景气", "复苏", "创新高",
)
_NEG = (
    "利空", "下调", "亏损", "不及预期", "暴跌", "减持", "处罚", "诉讼", "风险",
    "停产", "造假", "退市", "爆雷", "问询", "违规", "质押平仓",
)


def list_alt_families() -> list[dict[str, Any]]:
    out = []
    for fam, meta in ALT_FAMILIES.items():
        out.append(
            {
                "family": fam,
                "op": meta["op"],
                "label": meta["label"],
                "source": meta["source"],
                "windows": list(meta["windows"]),
                "hypothesis": meta["hypothesis"],
                "templates": [f"Alt.{meta['op']}({n})" for n in meta["windows"]],
            }
        )
    return out


def alt_family_templates() -> dict[str, list[str]]:
    return {
        fam: [f"Alt.{meta['op']}({n})" for n in meta["windows"]]
        for fam, meta in ALT_FAMILIES.items()
    }


def parse_alt_expression(expression: str) -> dict[str, Any] | None:
    m = _ALT_EXPR.match((expression or "").strip())
    if not m:
        return None
    op = m.group(1)
    n = max(1, min(int(m.group(2)), 60))
    fam = next((f for f, meta in ALT_FAMILIES.items() if meta["op"].lower() == op.lower()), None)
    if not fam:
        return None
    meta = ALT_FAMILIES[fam]
    return {
        "family": fam,
        "op": meta["op"],
        "window": n,
        "expression": f"Alt.{meta['op']}({n})",
        "hypothesis": meta["hypothesis"],
        "origin": ORIGIN_ALT,
        "source": meta.get("source"),
        "reverse": bool(meta.get("reverse")),
        "expected_sign": meta.get("expected_sign"),
    }


def is_alt_expression(expression: str) -> bool:
    return parse_alt_expression(expression) is not None


def _score_text(text: str) -> float:
    t = text or ""
    pos = sum(1 for w in _POS if w in t)
    neg = sum(1 for w in _NEG if w in t)
    if pos == 0 and neg == 0:
        return 0.0
    return (pos - neg) / (pos + neg)


def _norm_inst(code: str) -> str:
    c = normalize_symbol(code)
    if c.startswith(("5", "6", "9")):
        return f"SH{c}"
    return f"SZ{c}"


def _bare(code: str) -> str:
    return normalize_symbol(code)


async def _knowledge_rows(
    symbols: list[str],
    *,
    start: date,
    end: date,
    source_types: tuple[str, ...] | None = None,
) -> list[KnowledgeItem]:
    bare = [_bare(s) for s in symbols]
    factory = get_session_factory()
    start_dt = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    end_dt = datetime(end.year, end.month, end.day, 23, 59, 59, tzinfo=timezone.utc)
    async with factory() as db:
        q = select(KnowledgeItem).where(
            KnowledgeItem.status == "active",
            KnowledgeItem.data_asof >= start_dt,
            KnowledgeItem.data_asof <= end_dt,
        )
        if source_types:
            q = q.where(KnowledgeItem.source_type.in_(list(source_types)))
        rows = (await db.execute(q.limit(8000))).scalars().all()
    # filter by symbol intersection
    out: list[KnowledgeItem] = []
    bare_set = set(bare)
    for r in rows:
        syms = {normalize_symbol(x) for x in (r.symbols or []) if x}
        if syms & bare_set:
            out.append(r)
    return out


def _daily_series_change(daily: dict[str, float], window: int) -> dict[str, float]:
    """N-day change rate of a daily score series."""
    dates = sorted(daily.keys())
    out: dict[str, float] = {}
    for i, d in enumerate(dates):
        j = i - window
        if j < 0:
            continue
        cur = daily[d]
        prev = daily[dates[j]]
        denom = abs(prev) + 1e-6
        out[d] = (cur - prev) / denom
    return out


def _rolling_mean(daily: dict[str, float], window: int) -> dict[str, float]:
    dates = sorted(daily.keys())
    out: dict[str, float] = {}
    for i, d in enumerate(dates):
        if i + 1 < window:
            continue
        seg = [daily[dates[k]] for k in range(i + 1 - window, i + 1)]
        out[d] = sum(seg) / window
    return out


async def _sentiment_daily(symbol: str, start: date, end: date) -> dict[str, float]:
    rows = await _knowledge_rows([symbol], start=start, end=end, source_types=("news", "rss", "bulletin"))
    buckets: dict[str, list[float]] = defaultdict(list)
    bare = _bare(symbol)
    for r in rows:
        syms = {normalize_symbol(x) for x in (r.symbols or [])}
        if bare not in syms:
            continue
        d = (r.data_asof.astimezone(timezone.utc).date().isoformat() if r.data_asof else "")[:10]
        if not d:
            continue
        buckets[d].append(_score_text(f"{r.title or ''} {r.body or ''}"))
    return {d: sum(vs) / len(vs) for d, vs in buckets.items() if vs}


async def _announcement_daily(symbol: str, start: date, end: date) -> dict[str, float]:
    from server.plugins.announcement_crawler import is_major_announcement

    rows = await _knowledge_rows(
        [symbol], start=start, end=end, source_types=("announcement",)
    )
    bare = _bare(symbol)
    daily: dict[str, float] = defaultdict(float)
    for r in rows:
        syms = {normalize_symbol(x) for x in (r.symbols or [])}
        if bare not in syms:
            continue
        d = (r.data_asof.astimezone(timezone.utc).date().isoformat() if r.data_asof else "")[:10]
        if not d:
            continue
        item = {"category": (r.meta or {}).get("category") or "", "title": r.title or ""}
        w = 1.0 if is_major_announcement(item) else 0.35
        daily[d] += w
    # also try live cninfo soft-fill for recent window
    try:
        from server.market import cninfo as cn

        live = cn.query_announcements_cninfo(bare, days=max(7, (end - start).days))
        for it in live.get("items") or []:
            d = str(it.get("published_at") or "")[:10]
            if len(d) < 10:
                continue
            if d < start.isoformat() or d > end.isoformat():
                continue
            w = 1.0 if is_major_announcement(it) else 0.35
            daily[d] = max(float(daily.get(d) or 0), w)
    except Exception as exc:  # noqa: BLE001
        logger.info("announcement live soft-fail %s: %s", bare, exc)
    return dict(daily)


def _graph_degree(symbol: str) -> float:
    """Current Neo4j 1-hop edge count for Company_{code} (snapshot heat)."""
    try:
        from server.memory import graph as g

        bare = _bare(symbol)
        name = f"公司_{bare}"
        nb = g.neighborhood(name, rel_filter=["MENTIONED_IN", "ABOUT", "DISCLOSES", "RELATED_EVENT"], limit=200)
        return float(len(nb.get("edges") or []))
    except Exception as exc:  # noqa: BLE001
        logger.info("graph degree soft-fail %s: %s", symbol, exc)
        return 0.0


async def _graph_heat_daily(symbol: str, start: date, end: date) -> dict[str, float]:
    """Proxy heat: daily KB mention count (+ optional constant neo4j degree scale)."""
    rows = await _knowledge_rows(
        [symbol], start=start, end=end, source_types=("news", "rss", "announcement", "bulletin")
    )
    bare = _bare(symbol)
    daily: dict[str, float] = defaultdict(float)
    for r in rows:
        syms = {normalize_symbol(x) for x in (r.symbols or [])}
        if bare not in syms:
            continue
        d = (r.data_asof.astimezone(timezone.utc).date().isoformat() if r.data_asof else "")[:10]
        if d:
            daily[d] += 1.0
    deg = _graph_degree(symbol)
    # blend static graph degree into each day as level component
    if deg > 0:
        for d in list(daily.keys()):
            daily[d] = daily[d] + math.log1p(deg) * 0.1
    return dict(daily)


def _money_flow_daily(symbol: str, start: date, end: date) -> dict[str, float]:
    try:
        rows, _src = fetch_money_flow(symbol, days=max(60, (end - start).days + 10))
    except Exception as exc:  # noqa: BLE001
        logger.info("money flow soft-fail %s: %s", symbol, exc)
        return {}
    out: dict[str, float] = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        if d < start.isoformat() or d > end.isoformat():
            continue
        v = r.get("net_ratio")
        if v is None:
            continue
        out[d] = float(v)
    return out


async def _factor_series_for_symbol(
    family: str,
    window: int,
    symbol: str,
    start: date,
    end: date,
) -> dict[str, float]:
    if family == "sentiment_momentum":
        base = await _sentiment_daily(symbol, start - timedelta(days=window + 5), end)
        return _daily_series_change(base, window)
    if family == "announcement_shock":
        base = await _announcement_daily(symbol, start - timedelta(days=window + 5), end)
        # rolling sum of shocks over N days
        dates = sorted(base.keys())
        out: dict[str, float] = {}
        for i, d in enumerate(dates):
            lo = max(0, i + 1 - window)
            out[d] = sum(base[dates[k]] for k in range(lo, i + 1))
        return {d: v for d, v in out.items() if start.isoformat() <= d <= end.isoformat()}
    if family == "graph_heat":
        base = await _graph_heat_daily(symbol, start - timedelta(days=window + 5), end)
        return _daily_series_change(base, window)
    if family == "money_flow":
        base = _money_flow_daily(symbol, start - timedelta(days=window + 5), end)
        if window <= 1:
            return {d: v for d, v in base.items() if start.isoformat() <= d <= end.isoformat()}
        return {
            d: v
            for d, v in _rolling_mean(base, window).items()
            if start.isoformat() <= d <= end.isoformat()
        }
    if family in _CF_FAMILIES:
        return await factor_series_for_family(family, window, symbol, start, end)
    return {}


def _close_panel(instruments: list[str], start: str, end: str) -> list[dict[str, Any]]:
    from server.core.tools import run_tool

    tr = run_tool(
        "query_dataset_features",
        {
            "instruments": instruments,
            "fields": ["$close", "$volume"],
            "start": start,
            "end": end,
        },
    )
    return list((tr.data or {}).get("panel") or [])


async def build_alt_panel(
    expression: str,
    *,
    start: str | None = None,
    end: str | None = None,
    universe: str = "CSI300",
    instruments: list[str] | None = None,
    max_instruments: int = 12,
) -> tuple[list[dict[str, Any]], str]:
    """Build date×instrument panel with factor + $close for IC pipeline."""
    parsed = parse_alt_expression(expression)
    if not parsed:
        raise ValueError(f"not an alt expression: {expression}")

    today = date.today()
    end_d = date.fromisoformat((end or today.isoformat())[:10])
    start_d = date.fromisoformat((start or (today - timedelta(days=180)).isoformat())[:10])
    fam = parsed["family"]
    window = int(parsed["window"])

    if instruments:
        insts = [_norm_inst(x) for x in instruments][:max_instruments]
    else:
        from server.core.tools import run_tool

        tr = run_tool("list_instruments", {"market": (universe or "csi300").lower()})
        raw = list((tr.data or {}).get("instruments") or [])[:max_instruments]
        insts = [_norm_inst(x) for x in raw] or ["SH600519", "SZ000001", "SH601318"]

    closes = _close_panel(insts, start_d.isoformat(), end_d.isoformat())
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for r in closes:
        inst = _norm_inst(str(r.get("instrument") or ""))
        d = str(r.get("date") or "")[:10]
        if not inst or len(d) < 10:
            continue
        by_key[(inst, d)] = {
            "date": d,
            "instrument": inst,
            "$close": r.get("$close") or r.get("close"),
            "$volume": r.get("$volume") or r.get("volume"),
            "factor": None,
        }

    for inst in insts:
        try:
            series = await _factor_series_for_symbol(fam, window, inst, start_d, end_d)
        except Exception as exc:  # noqa: BLE001
            logger.info("alt series soft-fail %s %s: %s", fam, inst, exc)
            series = {}
        for d, val in series.items():
            key = (inst, d)
            if key not in by_key:
                by_key[key] = {"date": d, "instrument": inst, "$close": None, "factor": None}
            try:
                by_key[key]["factor"] = float(val)
            except (TypeError, ValueError):
                by_key[key]["factor"] = None

    panel = sorted(by_key.values(), key=lambda r: (r["instrument"], r["date"]))
    mode = f"alt.{fam}.{ALT_FAMILIES[fam]['source']}"
    return panel, mode


def expand_alt_candidates(family: str = "all", *, count: int = 10) -> list[dict[str, Any]]:
    fams = list(ALT_FAMILIES.keys()) if family in ("all", "*", "alt", "alt_data") else [family]
    out: list[dict[str, Any]] = []
    for fam in fams:
        meta = ALT_FAMILIES.get(fam)
        if not meta:
            continue
        for n in meta["windows"]:
            expr = f"Alt.{meta['op']}({n})"
            out.append(
                {
                    "expression": expr,
                    "family": fam,
                    "rationale": meta["hypothesis"],
                    "hypothesis": meta["hypothesis"],
                    "source": "alt_template",
                    "origin": ORIGIN_ALT,
                }
            )
            if len(out) >= count:
                return out[:count]
    return out[:count]


async def ensure_alt_factors_seeded() -> dict[str, Any]:
    """Upsert catalog factors with origin=alt_data for UI / ranking."""
    from server.research import factors as factor_svc

    created = 0
    for fam, meta in ALT_FAMILIES.items():
        pending = fam in _CF_FAMILIES or fam == "money_flow"
        for n in meta["windows"]:
            expr = f"Alt.{meta['op']}({n})"
            name = f"alt_{fam}_{n}"
            await factor_svc.upsert_factor(
                name=name,
                category=fam,
                formula=expr,
                universe="CSI300",
                origin=ORIGIN_ALT,
                status=factor_svc.STATUS_PENDING_DATA if pending else None,
                meta={
                    "origin": ORIGIN_ALT,
                    "rationale": meta["hypothesis"],
                    "hypothesis": meta["hypothesis"],
                    "source": meta["source"],
                    "window": n,
                    "alt_family": fam,
                    "family": fam,
                    "family_label": meta["label"],
                    "reverse": bool(meta.get("reverse")),
                    "expected_sign": meta.get("expected_sign"),
                    **(
                        {
                            "pending_reason": (
                                "缺 capital_flows 数据"
                                if fam in _CF_FAMILIES
                                else "money_flow 源接口不可达"
                            )
                        }
                        if pending
                        else {}
                    ),
                },
            )
            created += 1
    return {"ok": True, "upserted": created, "families": list(ALT_FAMILIES.keys())}
