"""Acceptance: alt-data factor families wire into IC evaluate / catalog.

Usage:
  uv run --no-sync python scripts/alt_factors_acceptance.py
  uv run --no-sync python scripts/alt_factors_acceptance.py --eval MoneyFlow
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def main(*, eval_op: str | None) -> int:
    from server.research.alt_factors import (
        ALT_FAMILIES,
        ORIGIN_ALT,
        ensure_alt_factors_seeded,
        expand_alt_candidates,
        list_alt_families,
        parse_alt_expression,
    )
    from server.research.expression_engine import FAMILY_TEMPLATES, validate_expression
    from server.research.factor_mining import evaluate_expression

    print("=== Alt-data factor acceptance ===")
    fams = list_alt_families()
    print(f"families={len(fams)} origin={ORIGIN_ALT}")
    for f in fams:
        print(f"  - {f['family']}: {f['templates']}")

    missing = [k for k in ALT_FAMILIES if k not in FAMILY_TEMPLATES]
    if missing:
        print(f"FAIL: FAMILY_TEMPLATES missing {missing}")
        return 1

    cands = expand_alt_candidates("all", count=16)
    if len(cands) < 4:
        print(f"FAIL: expand_alt_candidates too few: {len(cands)}")
        return 1
    for c in cands:
        v = validate_expression(c["expression"])
        if not v.get("ok"):
            print(f"FAIL: invalid {c['expression']}: {v.get('error')}")
            return 1
        if c.get("origin") != ORIGIN_ALT:
            print(f"FAIL: origin != alt_data for {c['expression']}")
            return 1
    print(f"PASS validate {len(cands)} alt templates")

    seeded = await ensure_alt_factors_seeded()
    print(f"seed upserted={seeded.get('upserted')}")

    # Smoke-eval one expression (money_flow hits network; others use KB)
    op = (eval_op or "SentimentMomentum").strip()
    meta = next((m for m in ALT_FAMILIES.values() if m["op"].lower() == op.lower()), None)
    if meta is None and op in ALT_FAMILIES:
        meta = ALT_FAMILIES[op]
        op = meta["op"]
    if meta is None:
        print(f"FAIL: unknown eval op/family {eval_op}")
        return 1
    n = int(meta["windows"][0])
    expr = f"Alt.{meta['op']}({n})"
    parsed = parse_alt_expression(expr)
    assert parsed is not None
    print(f"evaluate {expr} …")
    ev = evaluate_expression(expr, universe="CSI300", horizon=5)
    print(
        f"  ok={ev.get('ok')} passed={ev.get('passed')} mode={ev.get('dataset_mode')} "
        f"ic={ev.get('ic')} icir={ev.get('icir')} fail={ev.get('fail_reason') or ev.get('error')}"
    )
    if not ev.get("ok"):
        print("FAIL: evaluate_expression not ok")
        return 1
    # Sparse alt panels often fail IC gate — pipeline shape is the acceptance bar
    splits = ev.get("splits") or {}
    if "test" not in splits and "train" not in splits:
        print("FAIL: missing split metrics shape")
        return 1
    print("PASS alt evaluate shape (IC gate may reject on sparse data)")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--eval", dest="eval_op", default="SentimentMomentum")
    args = p.parse_args()
    raise SystemExit(asyncio.run(main(eval_op=args.eval_op)))
