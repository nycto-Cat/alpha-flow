"""Smoke: factor mining survives invalid expressions."""
from __future__ import annotations

import asyncio

from server.research.factor_mining import evaluate_expression, run_mining_job


async def main() -> None:
    bad = evaluate_expression("Ref($close,-5)/$close")
    print("bad_ok", bad.get("ok"), "err", bad.get("error"))
    r = await run_mining_job(max_candidates=2, family="price")
    print(
        "job",
        {
            k: r.get(k)
            for k in ("candidates", "accepted", "rejected", "invalid", "errors", "duplicates")
        },
    )


if __name__ == "__main__":
    asyncio.run(main())
