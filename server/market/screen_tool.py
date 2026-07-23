"""screen_stocks tool — structured multi-factor stock screen on stock_snapshots."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.market import snapshots as snap


def screen_stocks(
    change_pct_min: float | None = None,
    change_pct_max: float | None = None,
    turnover_rate_min: float | None = None,
    turnover_rate_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_min: float | None = None,
    pe_max: float | None = None,
    pb_min: float | None = None,
    pb_max: float | None = None,
    volume_ratio_min: float | None = None,
    volume_ratio_max: float | None = None,
    industry: str | None = None,
    keyword: str | None = None,
    sort: str = "change_pct",
    order: str = "desc",
    top_n: int = 20,
    as_of: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """Filter latest full-market snapshot (or stock_daily when as_of set)."""
    filters = {
        k: v
        for k, v in {
            "change_pct_min": change_pct_min,
            "change_pct_max": change_pct_max,
            "turnover_rate_min": turnover_rate_min,
            "turnover_rate_max": turnover_rate_max,
            "market_cap_min": market_cap_min,
            "market_cap_max": market_cap_max,
            "pe_min": pe_min,
            "pe_max": pe_max,
            "pb_min": pb_min,
            "pb_max": pb_max,
            "volume_ratio_min": volume_ratio_min,
            "volume_ratio_max": volume_ratio_max,
            "industry": industry,
            "keyword": keyword,
            "sort": sort,
            "order": order,
            "as_of": as_of,
        }.items()
        if v is not None and v != ""
    }

    async def _run() -> dict[str, Any]:
        return await snap.screen_async(filters, top_n=top_n)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        data = asyncio.run(_run())
    else:
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            data = pool.submit(lambda: asyncio.run(_run())).result(timeout=120)

    asof_raw = data.get("snapshot_time")
    if asof_raw:
        try:
            asof_dt = datetime.fromisoformat(str(asof_raw).replace("Z", "+00:00"))
        except ValueError:
            asof_dt = datetime.now(timezone.utc)
    else:
        asof_dt = datetime.now(timezone.utc)

    items = data.get("items") or []
    hit = int(data.get("hit_count") or 0)
    tops = []
    for it in items[:5]:
        yi = it.get("total_market_cap_yi")
        tops.append(
            f"{it.get('symbol')} {it.get('name') or ''} "
            f"涨跌{it.get('change_pct')}% "
            f"市值{yi}亿 PE{it.get('pe')}"
        )
    label = data.get("data_label") or ""
    degraded = data.get("degraded_note")
    summary = (
        f"命中 {hit} 只（返回前 {len(items)}），"
        f"{label}；前五：{'；'.join(tops) if tops else '无'}"
    )
    if degraded:
        summary = f"{summary}。【{degraded}】请勿依据已忽略条件做选股结论。"
    return ToolResult(
        data=data,
        summary=summary,
        source=str(data.get("source") or "akshare.spot_em.screen"),
        data_asof=asof_dt,
        granularity="daily",
    )


SCREEN_STOCKS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "screen_stocks",
        "description": (
            "基于全市场快照按结构化条件筛选股票。"
            "默认用最新 stock_snapshots；传 as_of=YYYY-MM-DD 则查当日 stock_daily 收盘板。"
            "市值参数可用亿元（如 100 表示 100 亿）或元。"
            "若当前快照来源为新浪等降级源，换手率/PE/PB/市值/行业条件会因字段缺失被忽略；"
            "历史 as_of 日若无估值字段，PE/PB/市值/量比条件会提示「该日无估值数据」并忽略，价格类条件仍可用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "change_pct_min": {"type": "number", "description": "涨跌幅下限 %"},
                "change_pct_max": {"type": "number"},
                "turnover_rate_min": {"type": "number", "description": "换手率下限 %"},
                "turnover_rate_max": {"type": "number"},
                "market_cap_min": {"type": "number", "description": "总市值下限（亿或元）"},
                "market_cap_max": {"type": "number", "description": "总市值上限（亿或元）"},
                "pe_min": {"type": "number"},
                "pe_max": {"type": "number"},
                "pb_min": {"type": "number"},
                "pb_max": {"type": "number"},
                "volume_ratio_min": {"type": "number", "description": "量比下限"},
                "volume_ratio_max": {"type": "number"},
                "industry": {"type": "string"},
                "keyword": {"type": "string"},
                "sort": {"type": "string", "default": "change_pct"},
                "order": {"type": "string", "default": "desc"},
                "top_n": {"type": "integer", "default": 20},
                "as_of": {
                    "type": "string",
                    "description": "历史交易日 YYYY-MM-DD；省略则用最新实时快照",
                },
            },
        },
    },
}
