"""Acceptance checks for Alpha158 seed + expression compute."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def main() -> int:
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings
    from server.plugins.qlib_bridge import ensure_qlib_init
    from server.plugins.registry import get_plugins
    from server.research.factors import evaluate_and_store_factor
    from server.storage.models import Factor

    get_plugins(force=True)
    ensure_qlib_init(force=True)

    settings = get_settings()
    raw = settings.database_url or ""
    url = raw.replace("+asyncpg", "+psycopg") if "+asyncpg" in raw else raw
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)

    with Session() as db:
        n = db.scalar(select(func.count()).select_from(Factor).where(Factor.origin == "qlib_builtin"))
        print("qlib_builtin count:", n)
        assert n is not None and n >= 158, n
        for name in ("ROC60", "MA20", "CORR5"):
            row = db.execute(select(Factor).where(Factor.name == name)).scalar_one_or_none()
            assert row is not None and row.formula, name
            print(name, "=>", row.formula)

    # Spot-check qlib can compute expressions
    from server.core.tools import run_tool

    exprs = {
        "ROC60": "Ref($close, 60)/$close",
        "MA20": "Mean($close, 20)/$close",
        "CORR5": "Corr($close, Log($volume+1), 5)",
    }
    for name, expr in exprs.items():
        tr = run_tool(
            "query_dataset_features",
            {"instruments": "csi300", "fields": ["$close", expr], "start": None, "end": None},
        )
        panel = (tr.data or {}).get("panel") or []
        vals = [r.get("factor") if r.get("factor") is not None else r.get(expr) for r in panel[-30:]]
        ok_vals = [v for v in vals if v is not None]
        print(name, "mode=", (tr.data or {}).get("mode"), "n_vals=", len(ok_vals))
        assert len(ok_vals) >= 3, (name, tr.summary)

    # Evaluate the three classics
    with Session() as db:
        rows = (
            db.execute(select(Factor).where(Factor.name.in_(["ROC60", "MA20", "CORR5"])))
        ).scalars().all()
    for row in rows:
        # convert to async path via evaluate using id lookup
        from server.storage.db import get_session_factory

        factory = get_session_factory()
        async with factory() as adb:
            f = await adb.get(Factor, row.id)
            assert f is not None
            res = await evaluate_and_store_factor(f)
            print("eval", res.get("name"), "ic=", res.get("ic"), "status=", res.get("status"))
            assert res.get("ic") is not None

    print("ACCEPTANCE PASS")
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
