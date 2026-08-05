#!/usr/bin/env python
"""Diagnose empty factor cross-section / T+1 composite failures.

Usage:
  uv run python scripts/diag_factor_cs.py
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from server.plugins.qlib_bridge import (  # noqa: E402
    calendar_coverage,
    data_dir,
    ensure_qlib_init,
    list_instruments,
    query_dataset_features,
)
from server.research.composite import build_composite_day_context, resolve_prediction_score_day  # noqa: E402
from server.research.factor_cross_section import (  # noqa: E402
    MIN_CROSS_SECTION_SYMBOLS,
    coverage_stats_sync,
    load_factor_cross_sections_for_day,
    load_valid_factors_sync,
)


def main() -> int:
    root = data_dir()
    ok, msg = ensure_qlib_init()
    print("=== Qlib ===")
    print("QLIB_DATA_DIR", root)
    print("exists", root.exists() if root else False)
    print("init", ok, msg)
    print("calendar", calendar_coverage())

    tr = list_instruments("csi300")
    inst_count = int((tr.data or {}).get("count") or 0)
    print("\n=== Universe csi300 ===")
    print("instruments", inst_count, "|", tr.summary)
    if inst_count <= 6:
        print(
            "WARN: 仅 6 只 → Qlib 未就绪，正在用 stub 列表；"
            "Ubuntu 上请把 QLIB_DATA_DIR 设为 Linux 路径（勿用 O:/…）"
        )

    sd = resolve_prediction_score_day()
    print("\n=== Score day ===", sd)

    factors = load_valid_factors_sync(limit=30)
    print("\n=== Valid factors ===", len(factors))
    for f in factors[:6]:
        print(" ", f.get("name"), "|", (f.get("formula") or "")[:70])

    tr2 = query_dataset_features(
        "csi300", ["$close"], start=str(sd - timedelta(days=5)), end=str(sd)
    )
    data = tr2.data or {}
    panel = data.get("panel") or []
    mode = data.get("mode")
    print("\n=== D.features $close ===")
    print("mode", mode, "rows", len(panel), "note", data.get("note"))
    if mode in ("stub", "qlib_empty", "qlib_error"):
        print("FAIL: 无法从 Qlib 拉取 OHLCV，截面必然为空 → 运行 scripts/qlib_data_build.py --full")
    if panel:
        sd_rows = [r for r in panel if str(r.get("date"))[:10] == str(sd)]
        insts = {str(r.get("instrument")) for r in sd_rows}
        print("score_day rows", len(sd_rows), "distinct instruments", len(insts))

    if factors:
        raw = load_factor_cross_sections_for_day(
            factors[:8],
            trade_date=sd,
            universe="CSI300",
            prefer_db=True,
            write_through=False,
        )
        print("\n=== Cross-section (first 8 factors) ===")
        for f in factors[:8]:
            cs = raw.get(f["id"]) or {}
            flag = "OK" if len(cs) >= MIN_CROSS_SECTION_SYMBOLS else "THIN"
            print(f"  [{flag}] {f.get('name')}: {len(cs)} symbols")

    ctx = build_composite_day_context(score_day=sd, universe="CSI300")
    print("\n=== Composite ===")
    print("ok", ctx["ok"])
    print("reason", ctx.get("reason"))
    print("factor_zs", len(ctx.get("factor_zs") or {}))

    end = date.today()
    st = end - timedelta(days=14)
    cov = coverage_stats_sync(start=st, end=end, universe="csi300")
    print("\n=== DB cache (last 14d) ===")
    for d, stats in sorted((cov.get("by_date") or {}).items()):
        sym = stats.get("symbols", 0)
        tag = "POISON" if sym < MIN_CROSS_SECTION_SYMBOLS else "ok"
        print(f"  {d} symbols={sym} factors={stats.get('factors')} [{tag}]")

    if not ctx["ok"]:
        print(
            "\nFix checklist:"
            "\n  1. .env: QLIB_DATA_DIR=/data/qlib_data/cn_data  (Linux 绝对路径)"
            "\n  2. uv run python scripts/qlib_data_build.py --full --universe csi300"
            "\n  3. uv run python scripts/backfill_factor_cross_section.py --purge-thin --reset-checkpoint -v"
            "\n  4. 重启 API 后再跑 T+1"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
