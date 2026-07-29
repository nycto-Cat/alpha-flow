"""M3 validation: signal replay funnel after factor cross-section backfill."""
from __future__ import annotations

import asyncio
import json
from datetime import date

from server.trading.signal_replay import run_signal_replay


async def _run_window(label: str, start: date, end: date) -> dict:
    result = await run_signal_replay(
        start=start,
        end=end,
        top_k=4,
        max_position_pct=40.0,
        initial_cash=10000.0,
        universe="CSI300",
        exit_mode="rule_based",
        hold_days_max=3,
        take_profit_pct=5.0,
        stop_loss_pct=2.5,
        price_max=50.0,
        persist=False,
    )
    daily = result.get("daily") or []
    funnel = []
    for row in daily:
        meta = row.get("meta") or {}
        funnel.append(
            {
                "date": row.get("trade_date"),
                "raw_pool_n": meta.get("raw_pool_n", row.get("raw_pool_n")),
                "priced_n": meta.get("priced_n"),
                "affordable_n": meta.get("affordable_n"),
                "pool_empty_reason": meta.get("pool_empty_reason"),
                "trades": len(row.get("trades") or []),
            }
        )
    stats = result.get("trade_stats") or {}
    print(f"\n=== {label} ===")
    print(json.dumps({"trade_stats": stats, "funnel": funnel}, ensure_ascii=False, indent=2))
    raw_ns = [f.get("raw_pool_n") for f in funnel if f.get("raw_pool_n") is not None]
    ok = all((n or 0) > 0 for n in raw_ns) if raw_ns else False
    print(f"raw_pool_n all > 0: {ok}")
    return {"label": label, "trade_stats": stats, "funnel": funnel, "raw_pool_ok": ok}


async def main() -> None:
    r5 = await _run_window("5-day", date(2026, 7, 23), date(2026, 7, 29))
    r90 = await _run_window("90-day", date(2026, 4, 30), date(2026, 7, 29))
    print("\n=== SUMMARY ===")
    print(json.dumps({"5day": r5, "90day": r90}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
