"""Anti-mock acceptance: real Qlib backtest results must vary with params.

Three contrasts (any equal pair → FAIL):
  1. same factor, different ranges
  2. different factors, same range
  3. topk=10 vs topk=100, same factor/range
"""

from __future__ import annotations

import json
import sys
from typing import Any

from server.plugins.backtest_engine import run_factor_backtest
from server.plugins.qlib_bridge import calendar_coverage, ensure_qlib_init


def _fp(tr_data: dict[str, Any]) -> tuple[Any, ...]:
    m = tr_data.get("metrics") or {}
    return (
        round(float(m.get("annual_return") or 0), 6),
        round(float(m.get("excess_annual_return") or 0), 6),
        round(float(m.get("sharpe") or 0), 6),
        round(float(m.get("max_drawdown") or 0), 6),
        round(float(m.get("turnover") or 0), 6),
        int(tr_data.get("equity_points") or 0),
        int(tr_data.get("trades_count") or 0),
    )


def _run(**kwargs: Any) -> dict[str, Any]:
    tr = run_factor_backtest(**kwargs)
    data = tr.data if isinstance(tr.data, dict) else {}
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or tr.summary or "backtest failed")
    return data


def main() -> int:
    ok, msg = ensure_qlib_init()
    if not ok:
        print("FAIL: qlib init", msg)
        return 1
    first, last = calendar_coverage()
    print(f"coverage {first} → {last}")
    if first is None or last is None:
        print("FAIL: no calendar coverage")
        return 1

    # Stay inside coverage with enough trading days
    range_a = ("2024-01-15", "2024-06-28")
    range_b = ("2024-07-01", "2024-12-31")
    # Clamp range_b end to coverage
    if last.isoformat() < range_b[1]:
        range_b = (range_b[0], last.isoformat())
    if range_b[0] >= range_b[1]:
        print("FAIL: insufficient coverage for second range")
        return 1

    expr_mom = "Ref($close,5)/$close"
    expr_rev = "$close/Ref($close,5)-1"

    print("=== 1) same factor, different ranges ===")
    a1 = _run(
        factor_expression=expr_mom,
        topk=30,
        n_drop=5,
        start=range_a[0],
        end=range_a[1],
        name="acc-range-A",
    )
    a2 = _run(
        factor_expression=expr_mom,
        topk=30,
        n_drop=5,
        start=range_b[0],
        end=range_b[1],
        name="acc-range-B",
    )
    fp1, fp2 = _fp(a1), _fp(a2)
    print("range A", fp1)
    print("range B", fp2)
    if fp1 == fp2:
        print("FAIL: identical results for different ranges (mock suspected)")
        return 1
    print("PASS: different ranges → different results")

    print("=== 2) different factors, same range ===")
    b1 = _run(
        factor_expression=expr_mom,
        topk=30,
        n_drop=5,
        start=range_a[0],
        end=range_a[1],
        name="acc-mom",
    )
    b2 = _run(
        factor_expression=expr_rev,
        topk=30,
        n_drop=5,
        start=range_a[0],
        end=range_a[1],
        name="acc-rev",
    )
    fp3, fp4 = _fp(b1), _fp(b2)
    print("mom", fp3)
    print("rev", fp4)
    if fp3 == fp4:
        print("FAIL: identical results for different factors (mock suspected)")
        return 1
    print("PASS: different factors → different results")

    print("=== 3) topk=10 vs topk=100 ===")
    c1 = _run(
        factor_expression=expr_mom,
        topk=10,
        n_drop=2,
        start=range_a[0],
        end=range_a[1],
        name="acc-topk10",
    )
    c2 = _run(
        factor_expression=expr_mom,
        topk=100,
        n_drop=10,
        start=range_a[0],
        end=range_a[1],
        name="acc-topk100",
    )
    fp5, fp6 = _fp(c1), _fp(c2)
    print("topk10", fp5)
    print("topk100", fp6)
    if fp5 == fp6:
        print("FAIL: identical results for topk=10 vs 100 (mock suspected)")
        return 1
    print("PASS: topk=10 vs 100 → different results")

    # Coverage error path
    print("=== coverage error message ===")
    bad = run_factor_backtest(
        factor_expression=expr_mom,
        topk=10,
        start="2010-01-01",
        end="2010-06-01",
    )
    bad_data = bad.data if isinstance(bad.data, dict) else {}
    err = str(bad_data.get("error") or bad.summary or "")
    if "数据仅覆盖至" not in err and "数据起始于" not in err and "覆盖" not in err:
        print("FAIL: expected coverage error, got:", err[:200])
        return 1
    print("PASS: out-of-coverage raises explicit message")

    print(
        json.dumps(
            {
                "ok": True,
                "ids": [
                    a1.get("backtest_id"),
                    a2.get("backtest_id"),
                    b1.get("backtest_id"),
                    b2.get("backtest_id"),
                    c1.get("backtest_id"),
                    c2.get("backtest_id"),
                ],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
