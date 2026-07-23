"""batch_query_quote — multi-symbol live quotes via registered query_quote."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, run_tool

BATCH_QUOTE_LIMIT = 50

BATCH_QUERY_QUOTE_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "batch_query_quote",
        "description": (
            "一次查询多只 A 股最新报价（内部逐只调用 query_quote 并合并结果，上限 50 只）。"
            "多标的对比/并排分析时优先用本工具，勿虚构 batch_* 其它名称。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "股票代码列表，如 [\"000001\",\"600519\"]，最多 50 只",
                },
            },
            "required": ["symbols"],
        },
    },
}


def _normalize_symbols(symbols: Any = None, **extra: Any) -> list[str]:
    raw = symbols
    if raw is None:
        raw = extra.get("symbol") or extra.get("codes") or extra.get("symbol_list")
    out: list[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[,，\s;；]+", raw.strip())
        out = [p for p in parts if p]
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if item is None:
                continue
            s = str(item).strip()
            if s:
                out.append(s)
    # Dedupe preserve order
    seen: set[str] = set()
    uniq: list[str] = []
    for s in out:
        m = re.search(r"(\d{6})", s)
        code = m.group(1) if m else s
        if code not in seen:
            seen.add(code)
            uniq.append(code)
    return uniq[:BATCH_QUOTE_LIMIT]


def batch_query_quote(symbols: list[str] | str | None = None, **extra: Any) -> ToolResult:
    """Fetch quotes for many symbols; cap 50. Uses active query_quote handler."""
    codes = _normalize_symbols(symbols, **extra)
    if not codes:
        return ToolResult(
            data={"error": "symbols required", "items": [], "count": 0},
            summary="batch_query_quote 缺少 symbols 参数",
            source="alphaflow.batch_query_quote",
            data_asof=datetime.now(timezone.utc),
        )

    items: list[dict[str, Any]] = []
    asofs: list[datetime] = []
    ok_n = 0
    for code in codes:
        tr = run_tool("query_quote", {"symbol": code})
        data = tr.data if isinstance(tr.data, dict) else {}
        err = data.get("error")
        item = {
            "symbol": str(data.get("symbol") or code),
            "name": data.get("name"),
            "last": data.get("last"),
            "change_pct": data.get("change_pct"),
            "open": data.get("open"),
            "high": data.get("high"),
            "low": data.get("low"),
            "volume": data.get("volume"),
            "pe": data.get("pe"),
            "pb": data.get("pb"),
            "source": tr.source,
            "data_asof": tr.data_asof.isoformat() if tr.data_asof else None,
            "ok": err is None,
            "error": err,
            "summary": tr.summary,
        }
        items.append(item)
        if err is None:
            ok_n += 1
        if tr.data_asof:
            asofs.append(tr.data_asof)

    bits = []
    for it in items:
        if it.get("ok"):
            bits.append(
                f"{it['symbol']} 最新价 {it.get('last')} 涨跌幅 {it.get('change_pct')}%"
            )
        else:
            bits.append(f"{it['symbol']} 失败")
    summary = (
        f"批量行情 {ok_n}/{len(items)} 成功（上限 {BATCH_QUOTE_LIMIT}）："
        + "；".join(bits[:8])
        + ("…" if len(bits) > 8 else "")
    )
    asof = max(asofs) if asofs else datetime.now(timezone.utc)
    return ToolResult(
        data={
            "items": items,
            "count": len(items),
            "ok_count": ok_n,
            "symbols": codes,
        },
        summary=summary,
        source="alphaflow.batch_query_quote",
        data_asof=asof,
        granularity="realtime",
    )
