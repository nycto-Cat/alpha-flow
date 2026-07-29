"""M1: Probe akshare business segment data sources (one-off diagnostic)."""
from __future__ import annotations

import json
import sys
import time
from typing import Any

SAMPLES = [
    ("600519", "贵州茅台"),
    ("000001", "平安银行"),
    ("300750", "宁德时代"),
]


def _safe_call(name: str, fn) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        df = fn()
        elapsed = round(time.perf_counter() - t0, 2)
        if df is None:
            return {"ok": False, "error": "returned None", "elapsed_s": elapsed}
        cols = list(getattr(df, "columns", []))
        rows = len(df) if hasattr(df, "__len__") else 0
        preview = []
        if rows > 0:
            preview = df.head(3).to_dict(orient="records")
        return {
            "ok": True,
            "rows": rows,
            "columns": cols,
            "preview": preview,
            "elapsed_s": elapsed,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }


def probe_symbol(symbol: str, name: str) -> dict[str, Any]:
    import akshare as ak

    sym = symbol.zfill(6)
    out: dict[str, Any] = {"symbol": sym, "name": name, "apis": {}}

    out["apis"]["stock_zygc_em"] = _safe_call(
        "stock_zygc_em",
        lambda: ak.stock_zygc_em(symbol=sym),
    )
    time.sleep(0.5)
    out["apis"]["stock_zygc_ym"] = _safe_call(
        "stock_zygc_ym",
        lambda: ak.stock_zygc_ym(symbol=sym),
    )
    time.sleep(0.5)
    out["apis"]["stock_zyjs_ths"] = _safe_call(
        "stock_zyjs_ths",
        lambda: ak.stock_zyjs_ths(symbol=sym),
    )
    return out


def probe_production_apis() -> dict[str, Any]:
    import akshare as ak

    candidates: list[tuple[str, Any]] = []
    for attr in sorted(dir(ak)):
        low = attr.lower()
        if any(k in low for k in ("产量", "产销", "经营", "product", "output", "operate")):
            if "stock" in low or "company" in low:
                candidates.append((attr, getattr(ak, attr)))

    # Known candidates to try explicitly
    explicit = [
        "stock_profit_forecast_em",
        "stock_financial_analysis_indicator_em",
        "stock_notice_report",
    ]
    for name in explicit:
        if hasattr(ak, name):
            candidates.append((name, getattr(ak, name)))

    results: dict[str, Any] = {}
    seen = set()
    for name, fn in candidates:
        if name in seen:
            continue
        seen.add(name)
        if name == "stock_notice_report":
            results[name] = _safe_call(name, lambda f=fn: f(symbol="全部", date="20260101"))
        elif name in {"stock_profit_forecast_em", "stock_financial_analysis_indicator_em"}:
            results[name] = _safe_call(name, lambda f=fn: f(symbol="600519"))
        else:
            try:
                import inspect

                sig = inspect.signature(fn)
                if len(sig.parameters) >= 1:
                    results[name] = {"skipped": True, "reason": "needs symbol-specific probe"}
                else:
                    results[name] = _safe_call(name, fn)
            except Exception as exc:  # noqa: BLE001
                results[name] = {"ok": False, "error": str(exc)}
        time.sleep(0.3)
    return results


def main() -> int:
    report: dict[str, Any] = {"samples": [], "production_probe": {}}
    for sym, name in SAMPLES:
        report["samples"].append(probe_symbol(sym, name))
        time.sleep(1.0)
    report["production_probe"] = probe_production_apis()
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
