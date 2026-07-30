#!/usr/bin/env python
"""Isolated signal replay worker (subprocess entry; Windows spawn-safe)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import date
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


async def _run(run_id: str, params_path: Path) -> int:
    from server.logging_setup import setup_logging
    from server.storage.db import init_worker_engine, reset_engine
    from server.trading import signal_replay as sr

    setup_logging()
    reset_engine()
    init_worker_engine()

    raw = json.loads(params_path.read_text(encoding="utf-8"))
    start = date.fromisoformat(str(raw["start"])[:10])
    end = date.fromisoformat(str(raw["end"])[:10])

    try:
        result = await sr.run_signal_replay(
            start=start,
            end=end,
            top_k=int(raw.get("top_k") or 4),
            max_position_pct=float(raw.get("max_position_pct") or 40.0),
            initial_cash=float(raw.get("initial_cash") or sr.DEFAULT_INITIAL_CASH),
            universe=str(raw.get("universe") or "CSI300"),
            exit_mode=str(raw.get("exit_mode") or "rebalance"),
            hold_days_max=int(raw.get("hold_days_max") or 3),
            take_profit_pct=float(raw.get("take_profit_pct") or 5.0),
            stop_loss_pct=float(raw.get("stop_loss_pct") or 2.5),
            max_entries_per_day=int(raw.get("max_entries_per_day") or 2),
            market_filter=str(raw.get("market_filter") or "none"),
            min_cash_reserve=float(raw["min_cash_reserve"]) if raw.get("min_cash_reserve") is not None else None,
            hard_stop_pct=float(raw.get("hard_stop_pct") or 10.0),
            prediction_lookback_days=int(raw.get("prediction_lookback_days") or 5),
            prediction_hit_threshold=float(raw.get("prediction_hit_threshold") or 0.55),
            prediction_min_samples=int(raw.get("prediction_min_samples") or 10),
            prediction_bull_threshold=float(raw.get("prediction_bull_threshold") or 0.6),
            trailing_enabled=bool(raw.get("trailing_enabled")),
            trail_activate_pct=float(raw.get("trail_activate_pct") or 2.0),
            trail_pct=float(raw.get("trail_pct") or 1.5),
            decision_mode=str(raw.get("decision_mode") or "mechanical"),
            llm_model=raw.get("llm_model"),
            matrix_id=raw.get("matrix_id"),
            matrix_combo_key=raw.get("matrix_combo_key"),
            matrix_window_key=raw.get("matrix_window_key"),
            run_id=run_id,
            persist=True,
        )
        await sr.finish_run(run_id, status="done", summary=result.get("summary") or {})
        return 0
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).exception("replay worker failed run_id=%s: %s", run_id, exc)
        await sr.finish_run(run_id, status="failed", summary={"error": str(exc)})
        return 1
    finally:
        reset_engine()
        try:
            params_path.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Run signal replay in isolated process")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--params", required=True, help="JSON params file path")
    args = parser.parse_args()
    return asyncio.run(_run(args.run_id, Path(args.params)))


if __name__ == "__main__":
    raise SystemExit(main())
