"""Acceptance: LLM factor mining produces non-template exprs with hypotheses.

Usage:
  uv run --no-sync python scripts/llm_factor_mining_acceptance.py
  uv run --no-sync python scripts/llm_factor_mining_acceptance.py --mine-only
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def main(*, mine_only: bool, max_candidates: int) -> int:
    from server.research.factor_mining import (
        ORIGIN_LLM,
        all_template_expressions,
        mine_factor_candidates,
        run_mining_job,
    )

    print("=== LLM factor mining acceptance ===")
    mined = await mine_factor_candidates(family="all", count=min(8, max_candidates), use_llm=True)
    print(f"mine source={mined.get('source')} count={mined.get('count')} llm_meta={mined.get('llm_meta')}")
    cands = list(mined.get("candidates") or [])
    llm_cands = [c for c in cands if c.get("source") == "llm"]
    templates = all_template_expressions()

    if not llm_cands:
        print("FAIL: LLM channel produced 0 candidates (check ALPHAFLOW_LLM_* / fallback-only)")
        if mine_only:
            return 1
        print("Continuing full job to exercise template fallback…")
    else:
        ok_hyp = 0
        ok_novel = 0
        for c in llm_cands:
            expr = c["expression"]
            hyp = str(c.get("hypothesis") or c.get("rationale") or "").strip()
            novel = expr not in templates
            print(f"  LLM cand family={c.get('family')} novel={novel}")
            print(f"    expr={expr}")
            print(f"    hyp={hyp[:120]}")
            if hyp and "未给出" not in hyp:
                ok_hyp += 1
            if novel:
                ok_novel += 1
        if ok_hyp < len(llm_cands):
            print(f"FAIL: {len(llm_cands) - ok_hyp}/{len(llm_cands)} missing readable hypothesis")
            return 1
        if ok_novel < 1:
            print("FAIL: all LLM candidates match FAMILY_TEMPLATES expansions")
            return 1
        print(f"PASS mine-only: {ok_novel}/{len(llm_cands)} novel, all have hypotheses")

    if mine_only:
        return 0

    result = await run_mining_job(max_candidates=max_candidates, family="all")
    print(
        f"job source={result.get('mine_source')} candidates={result.get('candidates')} "
        f"accepted={result.get('accepted')} rejected={result.get('rejected')} "
        f"dup={result.get('duplicates')} invalid={result.get('invalid')}"
    )
    accepted_llm = []
    for d in result.get("details") or []:
        if d.get("status") != "accepted":
            continue
        fac = d.get("factor") or {}
        origin = d.get("origin") or fac.get("origin")
        if origin == ORIGIN_LLM or d.get("source") == "llm":
            accepted_llm.append(d)

    if not accepted_llm:
        # IC gate may reject all — still require that any LLM accepted (if any) are novel
        llm_attempted = [d for d in (result.get("details") or []) if d.get("source") == "llm"]
        if not llm_attempted:
            print("WARN: no LLM candidates reached evaluate (channel empty)")
            return 1 if not llm_cands else 0
        print(
            f"WARN: 0 LLM factors ingested this round "
            f"(IC gate / dedup); LLM evaluated={len(llm_attempted)}"
        )
        # Soft pass if mine channel already proven novel+hypothesis
        return 0 if llm_cands else 1

    bad = []
    for d in accepted_llm:
        expr = d.get("expression")
        hyp = str(d.get("hypothesis") or "").strip()
        if expr in templates:
            bad.append(f"template-hit {expr}")
        if not hyp or "未给出" in hyp:
            bad.append(f"no-hyp {expr}")
        else:
            print(f"  ACCEPTED llm_mined expr={expr}")
            print(f"    hyp={hyp[:160]}")
    if bad:
        print("FAIL ingested LLM factors:", "; ".join(bad))
        return 1
    print(f"PASS: {len(accepted_llm)} llm_mined factors novel + hypothesized")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mine-only", action="store_true")
    ap.add_argument("--max-candidates", type=int, default=6)
    args = ap.parse_args()
    raise SystemExit(asyncio.run(main(mine_only=args.mine_only, max_candidates=args.max_candidates)))
