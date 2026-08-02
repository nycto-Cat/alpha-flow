"""Tools + ToolResult contract (summary/source/data_asof).

Demo tools (query_quote / calc_simple_ma / probe_echo) register only when
ALPHAFLOW_DEMO_TOOLS=true. Active plugins with the same tool name always win
(registry same-name override — e.g. akshare_bridge.query_quote).
"""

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
    # realtime | daily | report | slow；None → check_freshness 按 daily（保守不扰民）
    granularity: str | None = None


ToolHandler = Callable[..., ToolResult]


def _asof() -> datetime:
    return datetime.now(timezone.utc)


def missing_symbol_result(source: str) -> ToolResult:
    """Hard-fail when a single-stock tool is called without symbol (no Moutai fallback)."""
    return ToolResult(
        data={"error": "missing symbol"},
        summary="缺少 symbol 参数，请明确股票代码后重试",
        source=source,
        data_asof=_asof(),
    )


def require_symbol(symbol: Any, *, source: str) -> tuple[str | None, ToolResult | None]:
    code = str(symbol or "").strip()
    if not code:
        return None, missing_symbol_result(source)
    return code, None


def query_quote(symbol: str | None = None, **_extra: Any) -> ToolResult:
    """Deterministic demo quote (no external market dependency in M1)."""
    code, err = require_symbol(symbol, source="alphaflow.demo.query_quote")
    if err is not None:
        return err
    assert code is not None
    symbol = code.upper()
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


def calc_simple_ma(symbol: str | None = None, window: int = 5, **extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="alphaflow.demo.calc_simple_ma")
    if err is not None:
        return err
    if "period" in extra and extra["period"] is not None:
        window = int(extra["period"])
    quote = query_quote(code)
    if isinstance(quote.data, dict) and quote.data.get("error") == "missing symbol":
        return quote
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


def query_financials(symbol: str | None = None, **_extra: Any) -> ToolResult:
    """Legacy demo financials — kept for direct imports; not registered in TOOL_HANDLERS.

    Prefer run_tool('query_financials') so akshare_bridge (active) wins.
    """
    code, err = require_symbol(symbol, source="alphaflow.demo.query_financials")
    if err is not None:
        return err
    assert code is not None
    symbol = code.upper()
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


DEMO_TOOL_NAMES = frozenset({"query_quote", "calc_simple_ma", "probe_echo"})

_DEMO_HANDLERS: dict[str, ToolHandler] = {
    "query_quote": query_quote,
    "calc_simple_ma": calc_simple_ma,
    "probe_echo": probe_echo,
}

_CORE_HANDLERS: dict[str, ToolHandler] = {}

_DEMO_SCHEMAS: list[dict[str, Any]] = [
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

_CORE_SCHEMAS: list[dict[str, Any]] = []


def register_core_market_tools() -> None:
    """Register always-on market tools (lazy import avoids circular deps)."""
    from server.market.batch_quote import BATCH_QUERY_QUOTE_SCHEMA, batch_query_quote
    from server.market.screen_tool import SCREEN_STOCKS_SCHEMA, screen_stocks

    _CORE_HANDLERS["screen_stocks"] = screen_stocks
    _CORE_HANDLERS["batch_query_quote"] = batch_query_quote
    names = {(s.get("function") or {}).get("name") for s in _CORE_SCHEMAS}
    if "screen_stocks" not in names:
        _CORE_SCHEMAS.append(SCREEN_STOCKS_SCHEMA)
    if "batch_query_quote" not in names:
        _CORE_SCHEMAS.append(BATCH_QUERY_QUOTE_SCHEMA)


# Mutable registries — sync_demo_tools() applies ALPHAFLOW_DEMO_TOOLS
TOOL_HANDLERS: dict[str, ToolHandler] = dict(_CORE_HANDLERS)
OPENAI_TOOL_SCHEMAS: list[dict[str, Any]] = list(_CORE_SCHEMAS)


def demo_tools_enabled() -> bool:
    try:
        from server.config import get_settings

        return bool(get_settings().demo_tools)
    except Exception:  # noqa: BLE001
        return False


def sync_demo_tools() -> bool:
    """Register or unregister demo tools per ALPHAFLOW_DEMO_TOOLS.

    Returns whether demo tools are enabled after sync.
    Plugin handlers/schemas always win on same tool names.
    """
    try:
        register_core_market_tools()
    except Exception:  # noqa: BLE001
        pass

    enabled = demo_tools_enabled()

    builtin_handler_ids = {id(h) for h in _DEMO_HANDLERS.values()} | {
        id(h) for h in _CORE_HANDLERS.values()
    }
    plugin_handlers = {
        k: v for k, v in TOOL_HANDLERS.items() if id(v) not in builtin_handler_ids
    }

    TOOL_HANDLERS.clear()
    TOOL_HANDLERS.update(_CORE_HANDLERS)
    if enabled:
        TOOL_HANDLERS.update(_DEMO_HANDLERS)
    TOOL_HANDLERS.update(plugin_handlers)

    builtin_names = set(DEMO_TOOL_NAMES) | {
        (c.get("function") or {}).get("name", "") for c in _CORE_SCHEMAS
    }
    builtin_names.discard("")

    # Preserve plugin schemas (including same-name overrides of demo/core)
    plugin_schemas: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in OPENAI_TOOL_SCHEMAS:
        n = (s.get("function") or {}).get("name")
        if not n or n in seen:
            continue
        if n in plugin_handlers or n not in builtin_names:
            plugin_schemas.append(s)
            seen.add(n)

    OPENAI_TOOL_SCHEMAS.clear()
    OPENAI_TOOL_SCHEMAS.extend(_CORE_SCHEMAS)
    if enabled:
        OPENAI_TOOL_SCHEMAS.extend(_DEMO_SCHEMAS)
    idx = {
        s["function"]["name"]: i
        for i, s in enumerate(OPENAI_TOOL_SCHEMAS)
        if s.get("function", {}).get("name")
    }
    for s in plugin_schemas:
        n = s["function"]["name"]
        if n in idx:
            OPENAI_TOOL_SCHEMAS[idx[n]] = s
        else:
            OPENAI_TOOL_SCHEMAS.append(s)
            idx[n] = len(OPENAI_TOOL_SCHEMAS) - 1
    return enabled


# Initial sync from env (default false → demos off)
try:
    sync_demo_tools()
except Exception:  # noqa: BLE001
    pass


def run_tool(name: str, arguments: dict[str, Any], *, role_id: str | None = None) -> ToolResult:
    sync_demo_tools()
    from server.core.freshness_policy import apply_tool_granularity_default

    if role_id:
        from server.core.roles import get_role
        from server.core.tool_scopes import (
            check_tool_scope,
            record_scope_violation,
            role_effective_scopes,
        )

        try:
            role = get_role(role_id)
            scopes = role_effective_scopes(role_id, role.allowed_scopes or None)
            denied_scope = check_tool_scope(
                name, role_id, allowed_scopes=list(scopes)
            )
            if denied_scope:
                import asyncio

                from server.core.loopref import get_main_loop

                async def _log_violation() -> None:
                    await record_scope_violation(
                        agent=role_id,
                        tool=name,
                        required_scope=denied_scope,
                        role_scopes=sorted(scopes),
                    )

                main = get_main_loop()
                if main is not None and main.is_running():
                    asyncio.run_coroutine_threadsafe(_log_violation(), main)
                else:
                    try:
                        asyncio.run(_log_violation())
                    except Exception:  # noqa: BLE001
                        pass
                return ToolResult(
                    data={"error": "scope_violation", "required_scope": denied_scope},
                    summary=f"工具 {name} 需要权限域 {denied_scope}，角色 {role_id} 未授权",
                    source="alphaflow.tools.scope",
                    data_asof=_asof(),
                )
        except KeyError:
            pass

    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        hint = ""
        if name in DEMO_TOOL_NAMES and not demo_tools_enabled():
            hint = "（演示工具未启用：设置 ALPHAFLOW_DEMO_TOOLS=true）"
        return ToolResult(
            data={"error": f"unknown tool: {name}"},
            summary=f"未知工具 {name}{hint}",
            source="alphaflow.tools",
            data_asof=_asof(),
        )
    try:
        result = handler(**arguments)
    except TypeError as exc:
        return ToolResult(
            data={"error": str(exc), "arguments": arguments},
            summary=f"工具 {name} 参数错误: {exc}",
            source="alphaflow.tools",
            data_asof=_asof(),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"error": str(exc)},
            summary=f"工具 {name} 执行失败: {exc}",
            source="alphaflow.tools",
            data_asof=_asof(),
        )
    return apply_tool_granularity_default(name, result)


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
            for key in (
                "symbol",
                "last",
                "change_pct",
                "ma",
                "window",
                "bar_count",
                "payload",
                "pe",
                "pb",
            ):
                if key in result.data:
                    compact[key] = result.data[key]
        raw = json.dumps(compact, ensure_ascii=False)
    text = f"{base}\n{raw}"
    if len(text) > max_chars:
        return text[: max_chars - 20] + "\n…(truncated)"
    return text


def canonical_tool_key(name: str, arguments: dict[str, Any]) -> str:
    return f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)}"
