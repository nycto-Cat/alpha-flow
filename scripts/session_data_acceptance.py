"""Acceptance: freshness veto calendar + quote asof + 000688 stock/index split."""

from __future__ import annotations

import asyncio
from datetime import timedelta, timezone

from server.core.freshness_policy import (
    evaluate_tool_freshness,
    format_close_badge,
    last_trading_close,
)
from server.core.guardrails import check_freshness, run_risk_gate
from server.core.tools import ToolResult, run_tool
from server.market import instrument_registry as ireg


async def main() -> None:
    close = last_trading_close()
    after_hours = (close + timedelta(hours=1)).astimezone(timezone.utc)

    # Freshness: close quote after hours → asof_close info, NOT veto
    q = ToolResult(
        data={"last": 1},
        summary="q",
        source="tencent.gtimg",
        data_asof=close,
        granularity="realtime",
    )
    raw = evaluate_tool_freshness(q, now=after_hours)
    assert any(x["code"] == "asof_close" for x in raw), raw
    assert not any(x["code"] == "freshness" for x in raw), raw

    # Daily kline at last close → no freshness
    k = ToolResult(
        data={"bars": []},
        summary="k",
        source="akshare.kline.em",
        data_asof=close,
        granularity="daily",
    )
    assert evaluate_tool_freshness(k, now=after_hours) == []

    # True stale → veto severity
    stale = ToolResult(
        data={"last": 1},
        summary="stale",
        source="tencent.gtimg",
        data_asof=close - timedelta(days=3),
        granularity="realtime",
    )
    raw_s = evaluate_tool_freshness(stale, now=after_hours)
    assert any(x["code"] == "freshness" and x["severity"] == "veto" for x in raw_s), raw_s
    gate = await run_risk_gate(
        "分析结论",
        tool_results=[stale],
        evidence_card_ids=["c1"],
        skip_llm=True,
    )
    assert gate.decision == "veto", gate
    print("PASS: freshness calendar + true stale veto")
    print("badge:", format_close_badge(close))

    # 000688 stock resolve
    ireg.ensure_bootstrap()
    stock = ireg.resolve_stock("000688")
    assert stock["code"] == "000688"
    assert stock["market"] == "sz"
    assert stock.get("name") == "国城矿业"
    try:
        ireg.resolve_index("000688")
        raise AssertionError("bare 000688 index should fail")
    except ValueError as e:
        assert "歧义" in str(e)
    idx = ireg.resolve_index("科创50")
    assert idx["code"] == "000688"
    idx2 = ireg.resolve_index("index:000688")
    assert idx2["code"] == "000688"
    print("PASS: 000688 stock vs index resolve")

    # Live quote name check
    from server.plugins.registry import sync_tools_from_plugins

    sync_tools_from_plugins()
    tr = run_tool("query_quote", {"symbol": "000688"})
    assert "国城" in (tr.summary or "") or "国城" in str((tr.data or {}).get("name") or ""), tr.summary
    assert "科创50" not in (tr.summary or "")
    # trade time asof should not be midnight-only
    assert tr.data_asof is not None
    print("PASS: query_quote 000688 →", tr.summary[:80], "asof=", tr.data_asof, "src=", tr.source)

    # Index explicit
    ti = run_tool("query_index", {"code": "科创50"})
    assert ti.data and not ti.data.get("error"), ti.summary
    print("PASS: query_index 科创50 →", ti.summary[:80])

    # Ambiguity interception
    bad = run_tool("query_index", {"code": "000688"})
    assert bad.data and bad.data.get("error") and "歧义" in str(bad.data.get("error")), bad
    print("PASS: bare index:000688 rejected →", bad.summary[:80])

    # Name mismatch hard fail
    try:
        ireg.assert_name_matches_stock(code="000688", got_name="科创50", expected_name="国城矿业")
        raise AssertionError("should raise")
    except ValueError as e:
        assert "歧义" in str(e)
    print("PASS: name consistency intercept")

    print("ALL session-data acceptance done.")


if __name__ == "__main__":
    asyncio.run(main())
