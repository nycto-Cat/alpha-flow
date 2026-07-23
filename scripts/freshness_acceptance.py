"""Acceptance: freshness granularity — no false stale banners after close / for daily K."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from server.core.freshness_policy import (
    evaluate_tool_freshness,
    format_close_badge,
    last_trading_close,
)
from server.core.guardrails import check_freshness, run_risk_gate
from server.core.tools import ToolResult


def _quote(*, asof_offset_days: int = 0) -> ToolResult:
    close = last_trading_close()
    asof = close + timedelta(days=asof_offset_days)
    return ToolResult(
        data={"last": 10.0},
        summary="demo quote",
        source="akshare.quote.sina",
        data_asof=asof,
        granularity="realtime",
    )


def _kline(*, asof_offset_days: int = 0) -> ToolResult:
    close = last_trading_close()
    asof = close + timedelta(days=asof_offset_days)
    return ToolResult(
        data={"bars": []},
        summary="demo kline",
        source="akshare.kline.em",
        data_asof=asof,
        granularity="daily",
    )


async def main() -> None:
    close = last_trading_close()

    # 1) Simulate after-hours: now = last close + 1h
    from datetime import timezone

    after_hours = (close + timedelta(hours=1)).astimezone(timezone.utc)
    raw_ah = evaluate_tool_freshness(_quote(), now=after_hours)
    assert not any(x["code"] == "freshness" for x in raw_ah), raw_ah
    assert any(x["code"] == "asof_close" for x in raw_ah), raw_ah
    print("PASS: after-hours (simulated) quote → asof_close, no freshness")

    # 2) Daily kline at last close → no banner
    k_issues = check_freshness([_kline()])
    assert not any(i.code in {"freshness", "report_stale"} for i in k_issues), k_issues
    gate_k = await run_risk_gate(
        "技术分析 MACD",
        tool_results=[_kline()],
        evidence_card_ids=["c1"],
        skip_llm=True,
    )
    assert "数据可能过期" not in gate_k.sanitized_text
    print("PASS: daily kline → no stale banner")

    # 3) True stale realtime: older than last close
    stale_q = _quote(asof_offset_days=-3)
    raw = evaluate_tool_freshness(stale_q, now=after_hours)
    assert any(x["code"] == "freshness" for x in raw), raw
    gate_s = await run_risk_gate(
        "分析",
        tool_results=[stale_q],
        evidence_card_ids=["c1"],
        skip_llm=True,
    )
    assert gate_s.decision == "veto"
    assert any(x["code"] == "freshness" for x in evaluate_tool_freshness(stale_q))
    print("PASS: true stale realtime → freshness veto")

    # 4) Guilt-free: sina-only at last close after hours
    only_sina = ToolResult(
        data={"last": 1},
        summary="sina",
        source="akshare.quote.sina",
        data_asof=close,
        granularity="realtime",
    )
    g = evaluate_tool_freshness(only_sina, now=after_hours)
    assert not any(x["code"] == "freshness" for x in g), g
    print("PASS: sina-only after close → no guilt banner")

    print("badge sample:", format_close_badge(close))
    print("ALL freshness acceptance checks done.")


if __name__ == "__main__":
    asyncio.run(main())
