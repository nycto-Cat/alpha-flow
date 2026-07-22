#!/usr/bin/env python
"""Build / update local Qlib binary dataset from akshare multi-source hist.

Usage:
  uv run --no-sync python scripts/qlib_data_build.py --full
  uv run --no-sync python scripts/qlib_data_build.py --full --universe csi300
  uv run --no-sync python scripts/qlib_data_build.py --update
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Ensure repo root on sys.path when run as script
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AlphaFlow Qlib dataset build/update")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--full", action="store_true", help="全量重建 → QLIB_DATA_DIR.new → 替换")
    mode.add_argument("--update", action="store_true", help="增量更新最近 N 个交易日")
    parser.add_argument(
        "--universe",
        default="all",
        help="股票池：all（默认全 A / stock_snapshots）或 csi300",
    )
    parser.add_argument("--start", default="2008-01-01", help="全量起始日 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="结束日，默认最近交易日")
    parser.add_argument("--workers", type=int, default=8, help="并发线程数")
    parser.add_argument(
        "--no-skip",
        action="store_true",
        help="全量时不跳过已完成 CSV（强制重抓）",
    )
    parser.add_argument("--lookback", type=int, default=5, help="增量回看交易日数")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    # Also mirror to scheduler logger handlers if app logging is set up
    try:
        from server.logging_setup import setup_logging

        setup_logging()
    except Exception:  # noqa: BLE001
        pass

    from server.market import qlib_pipeline as qp

    if args.full:
        result = qp.run_full(
            universe=args.universe,
            start=args.start,
            end=args.end,
            workers=args.workers,
            skip_existing=not args.no_skip,
        )
    else:
        result = qp.run_update(
            universe=args.universe,
            lookback_days=args.lookback,
            workers=args.workers,
        )

    ok = bool(result.get("ok"))
    print(result.get("message") or ("ok" if ok else "failed"))
    if result.get("validation"):
        v = result["validation"]
        print(
            f"validation: last={v.get('last_trade_date')} "
            f"sample_ok={v.get('sample_ok')}/{v.get('sample_checked')} "
            f"source={v.get('source_label')}"
        )
        for err in (v.get("errors") or [])[:8]:
            print(f"  - {err}")
    if result.get("stage"):
        st = result["stage"]
        print(
            f"stage: ok={st.get('ok_count')} skipped={st.get('skipped')} "
            f"failed={st.get('failed_count')} csv={st.get('csv_files')} "
            f"votes={st.get('source_votes')}"
        )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
