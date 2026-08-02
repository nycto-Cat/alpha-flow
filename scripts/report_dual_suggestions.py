"""One-off delivery report: dual suggestions + weight cap demo."""

from __future__ import annotations

import asyncio
import json

from server.research.factor_weights import (
    apply_max_share_cap,
    normalize_final_weights,
)


async def main() -> None:
    from server.research.factor_suggestions import factor_suggestions_for_symbol
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import AgentPrediction

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(AgentPrediction.symbol)
                .distinct()
                .order_by(AgentPrediction.symbol.asc())
                .limit(20)
            )
        ).all()

    symbols = [str(r[0]) for r in rows][:3]
    if len(symbols) < 3:
        symbols = ["600519", "000001", "300750"]

    print("=== by_z suggestions (3 stocks) ===")
    by_z_report: dict[str, list[str]] = {}
    for sym in symbols[:3]:
        out = await factor_suggestions_for_symbol(sym, limit=3)
        names = [f"{x['name']}(z={x.get('z')})" for x in out.get("by_z") or []]
        by_z_report[sym] = names
        print(f"{sym}: {', '.join(names) or '(empty)'}")

    print("\n=== weight cap Top8 (before vs after 15%) ===")
    raw = [708.16, 12.0, 8.0, 5.0, 4.0, 3.0, 2.0, 1.0]
    labels = [f"F{i+1}" for i in range(len(raw))]
    before = normalize_final_weights(raw)
    after = apply_max_share_cap(before, 0.15)
    print(f"{'factor':<8} {'before':>12} {'after':>12}")
    for lab, b, a in zip(labels, before, after):
        print(f"{lab:<8} {b:12.6f} {a:12.6f}")
    print(f"{'SUM':<8} {sum(before):12.6f} {sum(after):12.6f}")
    print(f"{'MAX':<8} {max(before):12.6f} {max(after):12.6f}")

    print("\nJSON:", json.dumps(by_z_report, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
