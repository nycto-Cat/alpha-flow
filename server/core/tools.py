"""M1 deterministic tools + ToolResult contract (summary/source/data_asof)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


class ToolResult(BaseModel):
    """Mandatory return shape for every tool (plan §3.1)."""

    data: Any
    summary: str
    source: str
    data_asof: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    persist: bool = False


ToolHandler = Callable[..., ToolResult]


def _asof() -> datetime:
    return datetime.now(timezone.utc)


def query_quote(symbol: str = "600519", **_extra: Any) -> ToolResult:
    """Deterministic demo quote (no external market dependency in M1)."""
    symbol = (symbol or "").strip().upper() or "UNKNOWN"
    # Stable pseudo price from symbol hash
    digest = int(hashlib.md5(symbol.encode()).hexdigest()[:8], 16)
    price = 10 + (digest % 10000) / 100
    change_pct = ((digest // 7) % 200 - 100) / 100
    bars = [
        {
            "i": i,
            "close": round(price * (1 + ((i % 13) - 6) * 0.002), 4),
            "volume": 1000 + (i * 17) % 5000,
        }
        for i in range(500)
    ]
    data = {
        "symbol": symbol,
        "last": round(price, 4),
        "change_pct": round(change_pct, 4),
        "bars": bars,
        "bar_count": len(bars),
    }
    summary = (
        f"{symbol} 最新价 {data['last']}，涨跌幅 {data['change_pct']}%，"
        f"共 {len(bars)} 根演示 K 线（已摘要，未向模型回灌全量）。"
    )
    return ToolResult(
        data=data,
        summary=summary,
        source="alphaflow.demo.query_quote",
        data_asof=_asof(),
    )


def calc_simple_ma(symbol: str, window: int = 5, **extra: Any) -> ToolResult:
    if "period" in extra and extra["period"] is not None:
        window = int(extra["period"])
    quote = query_quote(symbol)
    bars = quote.data["bars"]
    window = max(2, min(int(window), 60))
    closes = [b["close"] for b in bars[-window:]]
    ma = sum(closes) / len(closes)
    data = {
        "symbol": quote.data["symbol"],
        "window": window,
        "ma": round(ma, 4),
        "last": quote.data["last"],
    }
    return ToolResult(
        data=data,
        summary=(
            f"{data['symbol']} MA{window}={data['ma']}，"
            f"最新价 {data['last']}（演示指标，来源本地确定性工具）。"
        ),
        source="alphaflow.demo.calc_simple_ma",
        data_asof=_asof(),
    )


def probe_echo(payload: str = "ping", **extra: Any) -> ToolResult:
    """Tiny tool used to construct identical repeated calls for loop-detection tests."""
    if not payload and extra.get("message"):
        payload = str(extra["message"])
    elif extra.get("message") and payload == "ping":
        payload = str(extra["message"])
    return ToolResult(
        data={"payload": payload, "echo": payload},
        summary=f"echo={payload}",
        source="alphaflow.demo.probe_echo",
        data_asof=_asof(),
    )


def query_financials(symbol: str = "600519", **_extra: Any) -> ToolResult:
    """Deterministic demo financials snapshot."""
    symbol = (symbol or "").strip().upper() or "UNKNOWN"
    digest = int(hashlib.md5(f"fin:{symbol}".encode()).hexdigest()[:8], 16)
    pe = 8 + (digest % 400) / 10
    pb = 1 + (digest % 50) / 10
    revenue = 100 + (digest % 900)
    data = {
        "symbol": symbol,
        "pe": round(pe, 2),
        "pb": round(pb, 2),
        "revenue": revenue,
        "currency": "CNY_yi",
    }
    return ToolResult(
        data=data,
        summary=(
            f"{symbol} 演示财务：PE {data['pe']}，PB {data['pb']}，"
            f"营收约 {data['revenue']} 亿元（本地确定性工具）。"
        ),
        source="alphaflow.demo.query_financials",
        data_asof=_asof(),
    )


TOOL_HANDLERS: dict[str, ToolHandler] = {
    "query_quote": query_quote,
    "calc_simple_ma": calc_simple_ma,
    "probe_echo": probe_echo,
    "query_financials": query_financials,
}


OPENAI_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "query_quote",
            "description": "查询标的最新价与演示 K 线（确定性本地数据）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，如 600519"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_simple_ma",
            "description": "计算演示均线 MA。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "window": {"type": "integer", "default": 5},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_financials",
            "description": "查询演示财务指标（PE/PB/营收）。",
            "parameters": {
                "type": "object",
                "properties": {"symbol": {"type": "string"}},
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "probe_echo",
            "description": "回显探针（测试用）。",
            "parameters": {
                "type": "object",
                "properties": {"payload": {"type": "string"}},
                "required": [],
            },
        },
    },
]


def run_tool(name: str, arguments: dict[str, Any]) -> ToolResult:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return ToolResult(
            data={"error": f"unknown tool: {name}"},
            summary=f"未知工具 {name}",
            source="alphaflow.demo",
            data_asof=_asof(),
        )
    try:
        return handler(**arguments)
    except TypeError as exc:
        return ToolResult(
            data={"error": str(exc), "arguments": arguments},
            summary=f"工具 {name} 参数错误: {exc}",
            source="alphaflow.demo",
            data_asof=_asof(),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"error": str(exc)},
            summary=f"工具 {name} 执行失败: {exc}",
            source="alphaflow.demo",
            data_asof=_asof(),
        )


def summarize_for_llm(result: ToolResult, *, max_chars: int = 1200) -> str:
    """Compress tool output before feeding the LLM (plan §2.3)."""
    # Prefer the mandatory summary; append compact data fingerprint if small.
    base = result.summary.strip()
    try:
        raw = json.dumps(result.data, ensure_ascii=False, default=str)
    except TypeError:
        raw = str(result.data)
    if len(raw) > 400:
        # Drop bulky arrays from the side-channel; summary already covers intent.
        compact = {
            "source": result.source,
            "data_asof": result.data_asof.isoformat(),
            "summary": base,
        }
        if isinstance(result.data, dict):
            for key in ("symbol", "last", "change_pct", "ma", "window", "bar_count", "payload"):
                if key in result.data:
                    compact[key] = result.data[key]
        raw = json.dumps(compact, ensure_ascii=False)
    text = f"{base}\n{raw}"
    if len(text) > max_chars:
        return text[: max_chars - 20] + "\n…(truncated)"
    return text


def canonical_tool_key(name: str, arguments: dict[str, Any]) -> str:
    return f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)}"
