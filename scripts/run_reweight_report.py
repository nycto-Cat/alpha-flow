"""Run reweight and print Top10 + weight sum."""
from __future__ import annotations

import asyncio

from server.research.factor_weights import list_latest_factor_weights, run_reweight


async def main() -> None:
    r = await run_reweight()
    print("reweight processed:", r.get("processed"))
    items = await list_latest_factor_weights(limit=500)
    total = sum(x["final_weight"] for x in items)
    print("weight_sum:", round(total, 9))
    print("--- Top10 ---")
    for i, x in enumerate(items[:10], 1):
        print(
            f"  {i}. {x['name']}: final={x['final_weight']:.6f} "
            f"base={x['base_weight']:.4f} mult={x['outcome_multiplier']:.4f}"
        )
    mom = next((x for x in items if x["name"] == "mom_20d"), None)
    if mom:
        print("mom_20d:", mom)


if __name__ == "__main__":
    asyncio.run(main())
