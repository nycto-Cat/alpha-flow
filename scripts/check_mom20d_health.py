"""mom_20d weight + panel z-score health check."""
from __future__ import annotations

import asyncio
import math

from sqlalchemy import select

from server.storage.db import get_session_factory
from server.storage.models import Factor, FactorEvaluation, FactorWeight


async def main() -> None:
    factory = get_session_factory()
    async with factory() as db:
        f = (await db.execute(select(Factor).where(Factor.name == "mom_20d"))).scalar_one_or_none()
        if not f:
            print("mom_20d not found")
            return
        w = (
            await db.execute(
                select(FactorWeight)
                .where(FactorWeight.factor_id == f.id)
                .order_by(FactorWeight.computed_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        ev = (
            await db.execute(
                select(FactorEvaluation)
                .where(FactorEvaluation.factor_id == f.id)
                .order_by(FactorEvaluation.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        print("mom_20d id", f.id)
        if w:
            print("weight final", w.final_weight, "base", w.base_weight, "meta", w.meta)
        if ev:
            print("eval icir", ev.icir, "meta blocked", (ev.meta or {}).get("icir_blocked"))
        # z health from ic series std
        if ev and ev.ic_series:
            ics = [float(x.get("ic") or 0) for x in ev.ic_series if x.get("ic") is not None]
            if ics:
                mu = sum(ics) / len(ics)
                var = sum((x - mu) ** 2 for x in ics) / len(ics)
                print("ic_series n", len(ics), "std", math.sqrt(var), "mean", mu)


if __name__ == "__main__":
    asyncio.run(main())
