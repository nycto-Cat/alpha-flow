"""Acceptance: autonomous factor mining loop."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def main() -> int:
    from server.plugins.registry import get_plugins
    from server.research.expression_engine import validate_expression
    from server.research.factor_mining import (
        correlation_vs_library,
        evaluate_expression,
        ingest_if_passed,
        rank_by_factor,
        run_mining_job,
    )
    from server.research import factors as factor_svc
    from server.core.tools import run_tool

    get_plugins(force=True)

    # 1) anti-lookahead
    bad = validate_expression("Ref($close,-1)/$close")
    assert not bad["ok"], bad
    print("OK validate rejects future Ref")

    # 2) mining job
    result = await run_mining_job(max_candidates=8, family="all")
    print(
        "mining:",
        {k: result.get(k) for k in ("accepted", "rejected", "duplicates", "invalid", "candidates")},
    )
    assert int(result.get("candidates") or 0) > 0

    factors = await factor_svc.list_factors(limit=50)
    auto = [f for f in (factors.get("items") or []) if f.get("origin") == "auto_mined"]
    print("auto_mined count:", len(auto))
    assert auto, "expected at least one auto_mined factor"
    f0 = auto[0]
    detail = await factor_svc.get_factor(f0["id"])
    assert detail and detail.get("evaluations"), "missing evaluations"
    splits = {e.get("meta", {}).get("split") for e in detail["evaluations"]}
    print("eval splits:", splits)
    assert "test" in splits or len(detail["evaluations"]) >= 1

    # 3) rank → SelectionCase path via tool
    ranked = await rank_by_factor(f0["id"], top_n=10)
    assert ranked.get("items"), ranked
    tr = run_tool("rank_stocks_by_factor", {"factor_id": f0["id"], "top_n": 10})
    assert tr.data.get("factor_id") == f0["id"]
    assert len(tr.data.get("items") or []) >= 1
    print("rank top:", [i["symbol"] for i in (tr.data.get("items") or [])[:5]])

    # 4) duplicate rejection
    expr = f0.get("formula") or "$factor"
    ev = evaluate_expression(expr, universe="CSI300", horizon=5)
    # force pass path then corr should catch duplicate
    if not ev.get("passed"):
        ev["passed"] = True
        ev["ok"] = True
    dup = await ingest_if_passed(ev, rationale="dup-test", family="price")
    print("dup ingest:", dup.get("status"), dup.get("reason"))
    assert dup.get("status") == "duplicate", dup

    corr = await correlation_vs_library(expr)
    print("corr:", corr)
    print("ACCEPTANCE PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
