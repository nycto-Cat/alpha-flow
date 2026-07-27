"""Supply-chain query tool for agents."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    from server.core.loopref import run_coro_on_main

    return run_coro_on_main(
        lambda: async_fn(*args, **kwargs),
        timeout=90,
        label="supply_chain",
    )


def query_supply_chain(
    symbol: str = "",
    direction: str = "both",
    **_extra: Any,
) -> ToolResult:
    """Return upstream/downstream supply-chain facts with quality labels."""
    from server.knowledge import supply_chain_extract as sc
    from server.market.symbol_sources import normalize_symbol

    sym = normalize_symbol(symbol or "")
    if not sym:
        return ToolResult(
            ok=False,
            data={"error": "missing symbol"},
            summary="query_supply_chain 缺少 symbol",
            source="plugin.supply_chain.query_supply_chain",
        )
    items = _run_async(sc.list_facts, symbol=sym, direction=direction or "both", limit=100)
    # Enforce quality_label for citation discipline
    for it in items:
        it["quality_label"] = sc.QUALITY_LABEL_ZH.get(it.get("quality") or "", it.get("quality"))
    global _LAST_SUCCESS
    _LAST_SUCCESS = _now()
    return ToolResult(
        ok=True,
        data={
            "symbol": sym,
            "direction": direction or "both",
            "items": items,
            "count": len(items),
            "citation_rule": "引用时必须保留 quality 标注（法定披露|互动易|研报估算）",
        },
        summary=f"{sym} 供应链事实 {len(items)} 条",
        source="plugin.supply_chain.query_supply_chain",
        data_asof=_LAST_SUCCESS.isoformat(),
    )


class SupplyChainPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="supply_chain",
        version="0.1.0",
        category="data",
        description="公司产能/市占/供应链关系（证据链）",
        env_keys=[],
        status="active",
        enabled_by_default=True,
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_supply_chain",
                description=(
                    "查询个股上/下游供应链关系（对方、关系类型、份额、营收占比、质量、期间、证据）。"
                    "引用时必须保留 quality 标注：法定披露|互动易|研报估算。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "六位股票代码"},
                        "direction": {
                            "type": "string",
                            "enum": ["both", "supply", "consume"],
                            "description": "both=双向；supply=本公司为供应方；consume=本公司为采购方",
                        },
                    },
                    "required": ["symbol"],
                },
            )
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {"query_supply_chain": query_supply_chain}

    def healthcheck(self) -> bool:
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.supply_chain",
            category="fundamental",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_SUCCESS,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail="company_supply_chain evidence facts",
        )
