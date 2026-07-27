"""Capital-flow tools: pool history, rank, market/external trend."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    from server.core.loopref import run_coro_on_main

    return run_coro_on_main(
        lambda: async_fn(*args, **kwargs),
        timeout=120,
        label="capital_flow",
    )


def _asof_dt(value: str | None) -> datetime:
    if not value:
        return _now()
    try:
        return datetime.fromisoformat(f"{value}T15:00:00+08:00").astimezone(timezone.utc)
    except ValueError:
        return _now()


def query_capital_flow(
    scope: str = "stock",
    key: str = "",
    days: int = 20,
    **_extra: Any,
) -> ToolResult:
    from server.market import capital_flow as cf

    global _LAST_SUCCESS, _LAST_ASOF
    if not key:
        return ToolResult(
            data={"ok": False, "error": "missing key"},
            summary="query_capital_flow 缺少 key",
            source="plugin.capital_flow.query_capital_flow",
            data_asof=_now(),
            granularity="daily",
        )
    data = _run_async(cf.query_flow, scope, key, days=int(days or 20))
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _asof_dt(data.get("data_asof"))
    n = len(data.get("items") or [])
    has_est = bool(data.get("has_estimate"))
    est_note = "；含量价估算值（非主力净流入）" if has_est else ""
    return ToolResult(
        data=data,
        summary=f"{scope}/{key} 近 {n} 日资金流{est_note}",
        source="plugin.capital_flow.query_capital_flow",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def _opt_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def intersect_rankings(
    flow_scope: str = "stock",
    flow_days: int = 5,
    flow_top_n: int = 50,
    price_min: float | None = None,
    price_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_max: float | None = None,
    composite_top_n: int = 50,
    composite_date: str | None = None,
    composite_universe: str = "CSI300",
    **_extra: Any,
) -> ToolResult:
    """Fetch flow + composite rankings server-side and intersect by symbol."""
    from server.market import capital_flow as cf
    from server.research import rank_intersect as ri
    from server.research.composite import rank_by_composite as _rank

    global _LAST_SUCCESS, _LAST_ASOF

    price_min = _opt_float(price_min if price_min is not None else _extra.get("price_min"))
    price_max = _opt_float(price_max if price_max is not None else _extra.get("price_max"))
    market_cap_min = _opt_float(
        market_cap_min if market_cap_min is not None else _extra.get("market_cap_min")
    )
    market_cap_max = _opt_float(
        market_cap_max if market_cap_max is not None else _extra.get("market_cap_max")
    )
    pe_max = _opt_float(pe_max if pe_max is not None else _extra.get("pe_max"))
    date_s = composite_date or _extra.get("date") or _extra.get("date_s")
    if date_s in ("latest", "now", ""):
        date_s = None

    flow_data = _run_async(
        cf.rank_flow,
        scope=flow_scope or "stock",
        days=int(flow_days or 5),
        top_n=int(flow_top_n or 50),
        price_min=price_min,
        price_max=price_max,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
        pe_max=pe_max,
    )
    # Align composite date to flow end / data_asof when caller omitted date
    aligned = date_s or flow_data.get("data_asof") or flow_data.get("end")
    try:
        comp_data = _rank(
            date_s=str(aligned) if aligned else None,
            top_n=int(composite_top_n or 50),
            bottom_n=10,
            universe=str(composite_universe or "CSI300"),
        )
    except Exception as exc:  # noqa: BLE001
        comp_data = {"ok": False, "skipped": True, "reason": str(exc), "long": [], "short": []}

    data = ri.compute_flow_composite_intersection(
        flow_data if isinstance(flow_data, dict) else {},
        comp_data if isinstance(comp_data, dict) else {},
        flow_asof=str(flow_data.get("data_asof") or flow_data.get("end") or "") or None,
        composite_asof=str(comp_data.get("date") or aligned or "") or None,
    )
    data["flow"] = {
        "data_asof": flow_data.get("data_asof"),
        "end": flow_data.get("end"),
        "count": len(flow_data.get("top") or flow_data.get("items") or []),
        "filters_applied": flow_data.get("filters_applied") or {},
    }
    data["composite"] = {
        "date": comp_data.get("date"),
        "skipped": comp_data.get("skipped"),
        "reason": comp_data.get("reason"),
        "count": len(comp_data.get("long") or []),
    }
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _asof_dt(str(data.get("flow_asof") or "") or None)
    return ToolResult(
        data=data,
        summary=ri.summarize_intersection(data),
        source="plugin.capital_flow.intersect_rankings",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def capital_flow_rank(
    scope: str = "industry",
    days: int = 1,
    top_n: int = 20,
    price_min: float | None = None,
    price_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_max: float | None = None,
    **_extra: Any,
) -> ToolResult:
    from server.market import capital_flow as cf

    global _LAST_SUCCESS, _LAST_ASOF
    # Allow filters via kwargs aliases from LLM plans
    price_min = _opt_float(price_min if price_min is not None else _extra.get("price_min"))
    price_max = _opt_float(price_max if price_max is not None else _extra.get("price_max"))
    market_cap_min = _opt_float(
        market_cap_min if market_cap_min is not None else _extra.get("market_cap_min")
    )
    market_cap_max = _opt_float(
        market_cap_max if market_cap_max is not None else _extra.get("market_cap_max")
    )
    pe_max = _opt_float(pe_max if pe_max is not None else _extra.get("pe_max"))
    data = _run_async(
        cf.rank_flow,
        scope=scope or "industry",
        days=int(days or 1),
        top_n=int(top_n or 20),
        price_min=price_min,
        price_max=price_max,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
        pe_max=pe_max,
    )
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _asof_dt(data.get("data_asof"))
    cov = float(data.get("real_coverage") or 0)
    note = data.get("note") or ""
    top = data.get("top") or data.get("items") or []
    head = "、".join(
        f"{it.get('scope_key')}({float(it.get('net_inflow') or 0)/1e8:.2f}亿)"
        for it in top[:3]
    )
    filt = data.get("filters_applied") or {}
    filt_s = (" 过滤=" + ",".join(f"{k}:{v:g}" for k, v in filt.items())) if filt else ""
    summary = (
        f"{scope} {days}日净流入排行 Top{len(top)}；真实源覆盖率 {cov:.0%}。"
        f"{' 含估算值。' if data.get('has_estimate') else ''}"
        f"{filt_s}"
        f"{(' 前三：' + head) if head else ''} {note}"
    ).strip()
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.capital_flow.capital_flow_rank",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def market_capital_trend(days: int = 20, **_extra: Any) -> ToolResult:
    from server.market import capital_flow as cf

    global _LAST_SUCCESS, _LAST_ASOF
    data = _run_async(cf.market_trend, days=int(days or 20))
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _asof_dt(data.get("data_asof"))
    latest = data.get("latest") or {}
    label = latest.get("external_label") or "—"
    net = float(latest.get("market_net_inflow") or 0)
    amt = float(latest.get("market_amount") or 0)
    est_note = "；含量价估算" if data.get("has_estimate") else ""
    return ToolResult(
        data=data,
        summary=(
            f"场内净流入 {net/1e8:.2f}亿，成交额 {amt/1e8:.0f}亿，"
            f"场外推断={label}{est_note}"
        ),
        source="plugin.capital_flow.market_capital_trend",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def capital_rotation(
    mode: str = "snapshot",
    days: int | None = None,
    top_n: int = 5,
    **_extra: Any,
) -> ToolResult:
    from server.research import capital_rotation as rot

    global _LAST_SUCCESS, _LAST_ASOF
    data = _run_async(
        rot.capital_rotation,
        mode or "snapshot",
        days=days,
        top_n=int(top_n or 5),
    )
    _LAST_SUCCESS = _now()
    asof = data.get("data_asof")
    if not asof:
        tds = data.get("trade_dates") or []
        asof = tds[-1] if tds else None
    _LAST_ASOF = _asof_dt(asof if isinstance(asof, str) else None)
    mode_s = data.get("mode") or mode
    note = data.get("inference_note") or rot.INFERENCE_NOTE
    if mode_s == "snapshot":
        ctx = data.get("context_label") or "—"
        top_in = "、".join(
            f"{x.get('scope_key')}" for x in (data.get("top_inflow") or [])[:3]
        )
        summary = f"板块轮动快照：上下文={ctx}；流入前三={top_in or '—'}。※{note}"
    elif mode_s == "pairs":
        n = len(data.get("pairs") or [])
        summary = f"跷跷板对 {n} 对（r<{rot.CORRELATION_THRESHOLD}）。※{note}"
    else:
        n = len(data.get("rotating") or [])
        summary = f"进行中的轮动推断 {n} 条。※{note}"
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.capital_flow.capital_rotation",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def query_flow_divergence(days: int = 5, top_n: int = 20, **_extra: Any) -> ToolResult:
    from server.research import flow_divergence as fd

    global _LAST_SUCCESS, _LAST_ASOF
    data = _run_async(fd.query_flow_divergence, days=int(days or 5), top_n=int(top_n or 20))
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _asof_dt(data.get("trade_date") if isinstance(data.get("trade_date"), str) else None)
    items = data.get("items") or []
    head = "、".join(
        f"{it.get('symbol')}({it.get('direction_label')})" for it in items[:5]
    )
    by_cal = data.get("count_by_caliber") or {}
    cal_note = ""
    if by_cal:
        cal_note = (
            f"（真实源 {by_cal.get('real_main', 0)} / "
            f"量能估算 {by_cal.get('volume_est', 0)}）"
        )
    summary = (
        f"量价/量能背离 {len(items)} 条{cal_note}"
        + (f"：{head}" if head else "")
        + "。真实源=主力/大单口径（main_net）；量能估算=上涨缩量/下跌放量结构，禁止称出货/派发。"
    )
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.capital_flow.query_flow_divergence",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


class CapitalFlowPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="capital_flow",
        version="0.3.0",
        category="data",
        description="资金流向池 + 板块轮动推断 + 量价/量能背离（口径分列）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_capital_flow",
                description=(
                    "查询单池资金流历史（个股/行业/板块/市场）。"
                    "估算数据为量价估算，禁止称为主力净流入。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "description": "stock|industry|board|market",
                        },
                        "key": {
                            "type": "string",
                            "description": "股票代码/行业名/板块名/ALL",
                        },
                        "days": {"type": "integer", "description": "默认20"},
                    },
                    "required": ["scope", "key"],
                },
            ),
            Tool(
                name="capital_flow_rank",
                description=(
                    "区间净流入排行（industry|board|stock）；"
                    "days=1|3|5|10 为区间内逐日加总。含估算时摘要会标注。"
                    "scope=stock 时可传 price_min/price_max/market_cap_min/"
                    "market_cap_max/pe_max，在 SQL 层按快照过滤（市值单位：亿）。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "description": "industry|board|stock",
                        },
                        "days": {"type": "integer", "description": "1|3|5|10"},
                        "top_n": {"type": "integer", "description": "默认20"},
                        "price_min": {
                            "type": "number",
                            "description": "个股最低价（元），仅 scope=stock",
                        },
                        "price_max": {
                            "type": "number",
                            "description": "个股最高价（元），仅 scope=stock；如「10块以下」→10",
                        },
                        "market_cap_min": {
                            "type": "number",
                            "description": "最低总市值（亿元），仅 scope=stock",
                        },
                        "market_cap_max": {
                            "type": "number",
                            "description": "最高总市值（亿元），仅 scope=stock",
                        },
                        "pe_max": {
                            "type": "number",
                            "description": "最高市盈率，仅 scope=stock",
                        },
                    },
                    "required": [],
                },
            ),
            Tool(
                name="intersect_rankings",
                description=(
                    "服务端计算资金流入排行 ∩ 因子复合打分排行（按 symbol）。"
                    "禁止在文本中臆断交集数量；缺明细时返回无法计算。"
                    "内部对齐两榜截至日（复合 date 默认=资金流 data_asof）。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "flow_scope": {"type": "string", "description": "默认 stock"},
                        "flow_days": {"type": "integer", "description": "1|3|5|10，默认5"},
                        "flow_top_n": {"type": "integer", "description": "默认50"},
                        "price_min": {"type": "number"},
                        "price_max": {"type": "number"},
                        "market_cap_min": {"type": "number"},
                        "market_cap_max": {"type": "number"},
                        "pe_max": {"type": "number"},
                        "composite_top_n": {"type": "integer", "description": "默认50"},
                        "composite_date": {
                            "type": "string",
                            "description": "YYYY-MM-DD；省略则用资金流 data_asof",
                        },
                        "composite_universe": {"type": "string", "description": "默认 CSI300"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="market_capital_trend",
                description="场内外水位序列、成交额趋势、场外推断标签（入场|离场|观望）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "description": "默认20"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="capital_rotation",
                description=(
                    "板块轮动统计推断：snapshot=流入/流出对照+上下文标签；"
                    "pairs=负相关跷跷板对；streaks=连续≥3日流出→流入清单。"
                    "结果为统计推断，禁止表述为确定的资金搬家事实。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "description": "snapshot|pairs|streaks",
                        },
                        "days": {
                            "type": "integer",
                            "description": "snapshot:1|3|5|10；pairs:默认60",
                        },
                        "top_n": {"type": "integer", "description": "pairs 返回对数，默认5"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="query_flow_divergence",
                description=(
                    "量价/量能背离清单。优先用 main_net_inflow（真实源）判真背离："
                    "价涨资出(warn/看空)、价跌资进(info/看多)。"
                    "main 为空时降级为量能背离(info/关注)，表述为量能结构偏弱/偏强，"
                    "禁止出货/派发措辞。evidence 与回检命中率按口径（真实源|量能估算）分列。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "days": {"type": "integer", "description": "窗口默认5"},
                        "top_n": {"type": "integer", "description": "默认20"},
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "query_capital_flow": query_capital_flow,
            "capital_flow_rank": capital_flow_rank,
            "intersect_rankings": intersect_rankings,
            "market_capital_trend": market_capital_trend,
            "capital_rotation": capital_rotation,
            "query_flow_divergence": query_flow_divergence,
        }

    def healthcheck(self) -> bool:
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.capital_flow",
            category="data",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_ASOF or _LAST_SUCCESS,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail="capital_flows + 轮动推断 + 量价/量能背离",
        )
