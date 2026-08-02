"""Quick serial vs batch eval timing (run: uv run python scripts/bench_mining_eval.py)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXPRS = [
    "Mean($close,10)/$close",
    "Std($close,20)/$close",
    "Corr($close,$volume,10)",
    "Delta($close,5)/$close",
    "($close-Ref($close,5))/Ref($close,5)",
    "Mean($volume,10)/$volume",
    "Std($volume,20)/$volume",
    "Corr($close,$volume,20)",
    "Delta($close,10)/$close",
    "Mean($close,20)/$close",
    "Std($close,10)/$close",
    "Corr($close,$volume,5)",
    "Delta($close,20)/$close",
    "($close-Ref($close,10))/Ref($close,10)",
    "Mean($close,30)/$close",
    "Std($close,30)/$close",
    "Corr($close,$volume,30)",
    "Delta($close,30)/$close",
    "($close-Ref($close,20))/Ref($close,20)",
    "Mean($close,5)/$close",
]


def main() -> int:
    from server.plugins.registry import get_plugins
    from server.research.factor_eval_batch import evaluate_expressions_batch, load_panels_batch
    from server.research.factor_mining import evaluate_expression

    get_plugins(force=True)

    t0 = time.perf_counter()
    for e in EXPRS:
        evaluate_expression(e, universe="CSI300", horizon=5)
    serial_ms = round((time.perf_counter() - t0) * 1000)

    t0 = time.perf_counter()
    panels, modes = load_panels_batch(EXPRS, universe="CSI300", horizon=5)
    evaluate_expressions_batch(
        EXPRS,
        universe="CSI300",
        horizon=5,
        panels=panels,
        modes=modes,
        verify_single_tolerance=None,
    )
    batch_ms = round((time.perf_counter() - t0) * 1000)

    pct = round(100 * (1 - batch_ms / max(serial_ms, 1)), 1)
    print(f"expressions={len(EXPRS)} serial_ms={serial_ms} batch_ms={batch_ms} reduction={pct}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
