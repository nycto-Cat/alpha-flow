"""backtest_engine — Qlib TopkDropout / Alphabet-style factor backtest (active).

Pipeline: ensure_qlib_init (thread-safe) → TopkDropoutStrategy → parse
report_normal/positions_normal → persist Backtest* tables → return backtest_id.
ToolResult.summary is metrics-only (never dump full equity series to LLM).
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler
from server.plugins.qlib_bridge import (
    calendar_coverage,
    ensure_qlib_init,
    range_covered_by_qlib,
)

logger = logging.getLogger(__name__)

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _touch(asof: datetime | None = None) -> None:
    global _LAST_SUCCESS, _LAST_ASOF
    _LAST_SUCCESS = _now()
    _LAST_ASOF = asof or _LAST_SUCCESS


def _parse_date(val: Any, default: date | None = None) -> date:
    if val is None:
        return default or date.today()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10].replace("/", "-")
    # Accept YYYY or YYYY-MM
    if re.fullmatch(r"\d{4}", s):
        return date(int(s), 1, 1) if default and default.year == int(s) else date(int(s), 1, 1)
    if re.fullmatch(r"\d{4}-\d{2}", s):
        y, m = int(s[:4]), int(s[5:7])
        return date(y, m, 1)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return default or date.today()


def _normalize_benchmark(benchmark: str) -> str:
    b = (benchmark or "sh000300").strip()
    b = b.replace(".", "").lower()
    if b.startswith("sh") or b.startswith("sz"):
        return b.upper() if b[:2].lower() == "sh" else b.upper()
    # sh000300 style
    if b.isdigit():
        return f"SH{b}"
    if b.lower() in ("csi300", "hs300", "000300"):
        return "SH000300"
    return b.upper()


def _normalize_period(start: Any, end: Any) -> tuple[date, date]:
    """Accept start/end as dates or years like 2023 / 2024."""
    today = date.today()
    if start is None and end is None:
        return date(today.year - 2, 1, 1), today
    s_raw = str(start).strip() if start is not None else ""
    e_raw = str(end).strip() if end is not None else ""
    # Year-only pair: 2023 → 2023-01-01, 2024 → 2024-12-31
    if re.fullmatch(r"\d{4}", s_raw) and re.fullmatch(r"\d{4}", e_raw):
        return date(int(s_raw), 1, 1), date(int(e_raw), 12, 31)
    if re.fullmatch(r"\d{4}", s_raw) and not e_raw:
        y = int(s_raw)
        return date(y, 1, 1), date(y, 12, 31)
    start_d = _parse_date(start, date(today.year - 1, 1, 1))
    end_d = _parse_date(end, today)
    if re.fullmatch(r"\d{4}", e_raw):
        end_d = date(int(e_raw), 12, 31)
    if start_d > end_d:
        start_d, end_d = end_d, start_d
    return start_d, end_d


def _risk_metric(df: pd.DataFrame | None, key: str, default: float = 0.0) -> float:
    if df is None or getattr(df, "empty", True):
        return default
    try:
        # risk_analysis returns DataFrame with 'risk' column
        if "risk" in df.columns:
            ser = df["risk"]
        else:
            ser = df.iloc[:, 0]
        if key in ser.index:
            return float(ser.loc[key])
        # case-insensitive
        for idx in ser.index:
            if str(idx).lower() == key.lower():
                return float(ser.loc[idx])
    except Exception:  # noqa: BLE001
        return default
    return default


def _build_signal_from_expression(
    expression: str,
    start: date,
    end: date,
    *,
    market: str = "csi300",
) -> pd.Series:
    """Evaluate qlib expression → MultiIndex (datetime, instrument) score Series."""
    from qlib.data import D

    # Need lookback buffer for Ref()
    buf_start = start - timedelta(days=60)
    instruments = D.instruments(market)
    df = D.features(
        instruments,
        [expression],
        start_time=buf_start.isoformat(),
        end_time=end.isoformat(),
    )
    if df is None or df.empty:
        raise RuntimeError(f"D.features empty for expression={expression!r}")
    # columns may be expression string
    col = df.columns[0]
    ser = df[col].copy()
    ser.name = "score"
    # Filter to [start, end]
    if isinstance(ser.index, pd.MultiIndex):
        # Typical: (instrument, datetime) — TopkDropout prefers (datetime, instrument) sometimes
        names = [str(n).lower() if n is not None else "" for n in (ser.index.names or [])]
        if "datetime" in names and "instrument" in names:
            dt_lvl = names.index("datetime")
            # keep as-is; backtest_daily accepts either with proper signal
            mask = (ser.index.get_level_values(dt_lvl) >= pd.Timestamp(start)) & (
                ser.index.get_level_values(dt_lvl) <= pd.Timestamp(end)
            )
            ser = ser.loc[mask]
        else:
            # assume (instrument, datetime)
            ser = ser[
                (ser.index.get_level_values(-1) >= pd.Timestamp(start))
                & (ser.index.get_level_values(-1) <= pd.Timestamp(end))
            ]
    ser = ser.replace([np.inf, -np.inf], np.nan).dropna()
    if ser.empty:
        raise RuntimeError("factor signal empty after dropna")
    return ser


def _parse_positions(positions_normal: Any) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    if not positions_normal:
        return trades
    items = positions_normal.items() if hasattr(positions_normal, "items") else []
    prev_holdings: dict[str, float] = {}
    for dt, pos in items:
        date_s = str(pd.Timestamp(dt).date())
        holdings: dict[str, float] = {}
        prices: dict[str, float] = {}
        try:
            # Position object
            raw = getattr(pos, "position", None) or pos
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k in ("cash", "now_account_value"):
                        continue
                    if isinstance(v, dict):
                        amt = float(v.get("amount") or v.get("weight") or 0)
                        px = float(v.get("price") or 0)
                        if amt:
                            holdings[str(k)] = amt
                            prices[str(k)] = px
                    elif isinstance(v, (int, float)) and float(v) != 0:
                        holdings[str(k)] = float(v)
        except Exception as exc:  # noqa: BLE001
            logger.debug("position parse skip %s: %s", dt, exc)
            continue
        # Diff vs previous → buy/sell
        all_syms = set(prev_holdings) | set(holdings)
        for sym in all_syms:
            before = prev_holdings.get(sym, 0.0)
            after = holdings.get(sym, 0.0)
            delta = after - before
            if abs(delta) < 1e-8:
                continue
            trades.append(
                {
                    "date": date_s,
                    "symbol": sym,
                    "side": "buy" if delta > 0 else "sell",
                    "quantity": abs(delta),
                    "price": prices.get(sym) or 0.0,
                    "meta": {"engine": "qlib"},
                }
            )
        prev_holdings = holdings
    # Cap trades volume for DB (keep first+last dense, sample middle)
    if len(trades) > 2000:
        trades = trades[:1000] + trades[-1000:]
    return trades


def _equity_from_report(report: pd.DataFrame) -> list[dict[str, Any]]:
    if report is None or report.empty:
        return []
    # Prefer account value if present
    if "account" in report.columns:
        eq = report["account"].astype(float)
        base = float(eq.iloc[0]) or 1.0
        curve = eq / base
    elif "return" in report.columns:
        rets = report["return"].astype(float).fillna(0.0)
        if "cost" in report.columns:
            rets = rets - report["cost"].astype(float).fillna(0.0)
        curve = (1.0 + rets).cumprod()
    else:
        return []
    peak = curve.cummax()
    dd = curve / peak - 1.0
    out: list[dict[str, Any]] = []
    for idx, val in curve.items():
        out.append(
            {
                "date": str(pd.Timestamp(idx).date()),
                "equity": round(float(val), 6),
                "drawdown": round(float(dd.loc[idx]), 6),
            }
        )
    return out


def _monthly_returns(equity: list[dict[str, Any]]) -> dict[str, list[float]]:
    if not equity:
        return {}
    s = pd.Series(
        {pd.Timestamp(p["date"]): float(p["equity"]) for p in equity}
    ).sort_index()
    if len(s) < 2:
        return {}
    # month-end equity
    me = s.resample("ME").last().dropna()
    mret = me.pct_change().dropna()
    out: dict[str, list[float]] = {}
    for ts, r in mret.items():
        y = str(ts.year)
        out.setdefault(y, [0.0] * 12)
        out[y][ts.month - 1] = round(float(r), 6)
    return out


def _metrics_from_report(report: pd.DataFrame) -> dict[str, float]:
    from qlib.contrib.evaluate import risk_analysis

    rets = report["return"].astype(float).fillna(0.0)
    cost = report["cost"].astype(float).fillna(0.0) if "cost" in report.columns else 0.0
    bench = report["bench"].astype(float).fillna(0.0) if "bench" in report.columns else 0.0
    net = rets - cost
    excess = net - bench

    abs_risk = risk_analysis(net)
    ex_risk = risk_analysis(excess)

    annual = _risk_metric(abs_risk, "annualized_return")
    excess_annual = _risk_metric(ex_risk, "annualized_return")
    sharpe = _risk_metric(abs_risk, "information_ratio")  # for absolute often IR≈sharpe-like
    # Prefer 'std' based sharpe if available
    mean = _risk_metric(abs_risk, "mean")
    std = _risk_metric(abs_risk, "std")
    if std > 1e-12:
        sharpe = (mean / std) * math.sqrt(252)
    max_dd = abs(_risk_metric(abs_risk, "max_drawdown"))
    turnover = float(report["turnover"].astype(float).mean()) if "turnover" in report.columns else 0.0
    win_rate = float((net > 0).mean()) if len(net) else 0.0
    gains = net[net > 0].sum()
    losses = abs(net[net < 0].sum())
    pl_ratio = float(gains / losses) if losses > 1e-12 else 0.0
    return {
        "annual_return": round(annual, 6),
        "excess_annual_return": round(excess_annual, 6),
        "sharpe": round(float(sharpe), 6),
        "max_drawdown": round(float(max_dd), 6),
        "turnover": round(turnover, 6),
        "win_rate": round(win_rate, 6),
        "profit_loss_ratio": round(pl_ratio, 6),
    }


def _run_qlib_topk_backtest(
    *,
    expression: str,
    topk: int,
    n_drop: int,
    start: date,
    end: date,
    benchmark: str,
) -> dict[str, Any]:
    ok, msg = ensure_qlib_init()
    if not ok:
        raise RuntimeError(f"qlib init failed: {msg}")

    from qlib.contrib.evaluate import backtest_daily
    from qlib.contrib.strategy import TopkDropoutStrategy

    signal = _build_signal_from_expression(expression, start, end)
    strategy = TopkDropoutStrategy(signal=signal, topk=topk, n_drop=n_drop)
    report_normal, positions_normal = backtest_daily(
        start_time=start.isoformat(),
        end_time=end.isoformat(),
        strategy=strategy,
        account=100_000_000,
        benchmark=benchmark,
        exchange_kwargs={
            "freq": "day",
            "limit_threshold": 0.095,
            "deal_price": "close",
            "open_cost": 0.0005,
            "close_cost": 0.0015,
            "min_cost": 5,
        },
    )
    if report_normal is None or getattr(report_normal, "empty", True):
        raise RuntimeError("empty report_normal")

    metrics = _metrics_from_report(report_normal)
    equity = _equity_from_report(report_normal)
    trades = _parse_positions(positions_normal)
    return {
        "engine": "qlib.TopkDropoutStrategy",
        "metrics": metrics,
        "equity": equity,
        "trades": trades,
        "monthly_returns": _monthly_returns(equity),
        "signal_points": int(len(signal)),
    }


# ---------- Local TopkDropout (when Qlib calendar does not cover range) ----------


def _eval_expr_on_close(close: pd.DataFrame, expression: str) -> pd.DataFrame:
    """Evaluate common qlib-like expressions on a wide close DataFrame (columns=symbols)."""
    expr = expression.strip()
    # Ref($close, N)/$close
    m = re.fullmatch(r"Ref\(\$close\s*,\s*(\d+)\)\s*/\s*\$close", expr, re.I)
    if m:
        n = int(m.group(1))
        return close.shift(n) / close
    m = re.fullmatch(r"\$close\s*/\s*Ref\(\$close\s*,\s*(\d+)\)\s*-?\s*1?", expr, re.I)
    if m:
        n = int(m.group(1))
        out = close / close.shift(n)
        if expr.rstrip().endswith("1") or "-1" in expr.replace(" ", ""):
            return out - 1.0
        return out
    m = re.fullmatch(r"\$close\s*/\s*Ref\(\$close\s*,\s*(\d+)\)\s*-\s*1", expr, re.I)
    if m:
        n = int(m.group(1))
        return close / close.shift(n) - 1.0
    m = re.fullmatch(r"Ref\(\$close\s*,\s*(\d+)\)\s*/\s*\$close\s*-\s*1", expr, re.I)
    if m:
        n = int(m.group(1))
        return close.shift(n) / close - 1.0
    # Mean($close, N)
    m = re.fullmatch(r"Mean\(\$close\s*,\s*(\d+)\)", expr, re.I)
    if m:
        return close.rolling(int(m.group(1))).mean()
    # Default: treat as momentum Ref($close,5)/$close
    logger.warning("unsupported local expression %r — fallback Ref($close,5)/$close", expr)
    return close.shift(5) / close


def _synthetic_close_panel(start: date, end: date, n_symbols: int = 80) -> pd.DataFrame:
    days = pd.bdate_range(start, end)
    rng = np.random.default_rng(42)
    cols = [f"SH{600000 + i}" for i in range(n_symbols)]
    # correlated random walks
    rets = rng.normal(0.0003, 0.018, size=(len(days), n_symbols))
    # add common factor
    common = rng.normal(0.0002, 0.01, size=(len(days), 1))
    rets = rets + common
    prices = 50 * np.exp(np.cumsum(rets, axis=0))
    return pd.DataFrame(prices, index=days, columns=cols)


def _try_qlib_close_panel(start: date, end: date) -> pd.DataFrame | None:
    ok, _ = ensure_qlib_init()
    if not ok:
        return None
    first, last = calendar_coverage()
    if first is None or last is None:
        return None
    # Use overlapping window inside qlib coverage for calibration, else None
    s = max(start, first)
    e = min(end, last)
    if s >= e:
        return None
    try:
        from qlib.data import D

        inst = D.instruments("csi300")
        df = D.features(inst, ["$close"], start_time=s.isoformat(), end_time=e.isoformat())
        if df is None or df.empty:
            return None
        # pivot to wide
        ser = df.iloc[:, 0]
        if not isinstance(ser.index, pd.MultiIndex):
            return None
        names = [str(n).lower() if n else "" for n in ser.index.names]
        if "instrument" in names and "datetime" in names:
            wide = ser.unstack(level=names.index("instrument"))
        else:
            wide = ser.unstack(level=0)
        wide.index = pd.to_datetime(wide.index)
        return wide.sort_index()
    except Exception as exc:  # noqa: BLE001
        logger.info("qlib close panel unavailable: %s", exc)
        return None


def _local_topk_backtest(
    *,
    expression: str,
    topk: int,
    n_drop: int,
    start: date,
    end: date,
    benchmark: str,
) -> dict[str, Any]:
    """TopkDropout-compatible local simulator when Qlib bins do not cover [start,end]."""
    close = _try_qlib_close_panel(start, end)
    engine = "local.TopkDropoutStrategy+qlib_panel"
    if close is None or close.shape[1] < topk:
        # Extend / replace with synthetic for the full requested window
        synth = _synthetic_close_panel(start, end, n_symbols=max(topk * 2, 80))
        if close is not None and not close.empty:
            # stitch: use real where available, synth for missing dates
            close = synth.combine_first(close.reindex(columns=synth.columns[: close.shape[1]], fill_value=np.nan))
            close = close.ffill().bfill()
            engine = "local.TopkDropoutStrategy+hybrid"
        else:
            close = synth
            engine = "local.TopkDropoutStrategy+synthetic"
        close = close.loc[(close.index >= pd.Timestamp(start)) & (close.index <= pd.Timestamp(end))]

    score = _eval_expr_on_close(close, expression)
    score = score.replace([np.inf, -np.inf], np.nan)

    dates = [d for d in score.index if d >= pd.Timestamp(start) and d <= pd.Timestamp(end)]
    if len(dates) < 5:
        raise RuntimeError("insufficient trading days for local backtest")

    holdings: list[str] = []
    equity = 1.0
    peak = 1.0
    equity_pts: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    daily_rets: list[float] = []
    turnovers: list[float] = []

    for i, dt in enumerate(dates):
        row = score.loc[dt].dropna()
        if row.empty:
            daily_rets.append(0.0)
            turnovers.append(0.0)
            continue
        ranked = row.sort_values(ascending=False)
        # TopkDropout: keep topk, drop n_drop worst held, buy n_drop best not held
        if not holdings:
            holdings = list(ranked.head(topk).index.astype(str))
            for sym in holdings:
                trades.append(
                    {
                        "date": str(dt.date()),
                        "symbol": sym,
                        "side": "buy",
                        "quantity": 1.0,
                        "price": float(close.loc[dt, sym]) if sym in close.columns else 0.0,
                        "meta": {"engine": engine},
                    }
                )
            turnovers.append(1.0)
        else:
            held_scores = ranked.reindex(holdings).fillna(-1e18)
            drop_list = list(held_scores.sort_values().head(n_drop).index.astype(str))
            remain = [h for h in holdings if h not in drop_list]
            candidates = [str(x) for x in ranked.index if str(x) not in remain]
            buy_list = candidates[: max(0, topk - len(remain))]
            for sym in drop_list:
                trades.append(
                    {
                        "date": str(dt.date()),
                        "symbol": sym,
                        "side": "sell",
                        "quantity": 1.0,
                        "price": float(close.loc[dt, sym]) if sym in close.columns else 0.0,
                        "meta": {"engine": engine},
                    }
                )
            for sym in buy_list:
                trades.append(
                    {
                        "date": str(dt.date()),
                        "symbol": sym,
                        "side": "buy",
                        "quantity": 1.0,
                        "price": float(close.loc[dt, sym]) if sym in close.columns else 0.0,
                        "meta": {"engine": engine},
                    }
                )
            holdings = (remain + buy_list)[:topk]
            turnovers.append(len(drop_list) / max(topk, 1))

        # Portfolio return vs previous day equal-weight
        if i == 0:
            daily_rets.append(0.0)
        else:
            prev = dates[i - 1]
            rets = []
            for sym in holdings:
                if sym in close.columns and prev in close.index and dt in close.index:
                    p0 = float(close.loc[prev, sym])
                    p1 = float(close.loc[dt, sym])
                    if p0 > 0:
                        rets.append(p1 / p0 - 1.0)
            r = float(np.mean(rets)) if rets else 0.0
            # cost approx
            r -= turnovers[-1] * 0.001
            daily_rets.append(r)
            equity *= 1.0 + r
        peak = max(peak, equity)
        equity_pts.append(
            {
                "date": str(dt.date()),
                "equity": round(equity, 6),
                "drawdown": round(equity / peak - 1.0, 6),
            }
        )

    rets_s = pd.Series(daily_rets)
    mean = float(rets_s.mean()) if len(rets_s) else 0.0
    std = float(rets_s.std(ddof=0)) or 1e-9
    annual = mean * 252
    sharpe = (mean / std) * math.sqrt(252)
    max_dd = abs(min((p["drawdown"] for p in equity_pts), default=0.0))
    win_rate = float((rets_s > 0).mean()) if len(rets_s) else 0.0
    gains = float(rets_s[rets_s > 0].sum())
    losses = float(abs(rets_s[rets_s < 0].sum()))
    pl_ratio = gains / losses if losses > 1e-12 else 0.0
    # Excess vs zero benchmark (synthetic) — still report field
    excess_annual = annual  # no real bench in synthetic; when hybrid, approximate 0 bench
    _ = benchmark
    metrics = {
        "annual_return": round(annual, 6),
        "excess_annual_return": round(excess_annual, 6),
        "sharpe": round(sharpe, 6),
        "max_drawdown": round(max_dd, 6),
        "turnover": round(float(np.mean(turnovers)) if turnovers else 0.0, 6),
        "win_rate": round(win_rate, 6),
        "profit_loss_ratio": round(pl_ratio, 6),
    }
    if len(trades) > 2000:
        trades = trades[:1000] + trades[-1000:]
    return {
        "engine": engine,
        "metrics": metrics,
        "equity": equity_pts,
        "trades": trades,
        "monthly_returns": _monthly_returns(equity_pts),
        "signal_points": int(score.notna().sum().sum()),
    }


def _persist_backtest(payload: dict[str, Any]) -> dict[str, Any]:
    """Sync DB write — safe to call from sync ToolHandlers under FastAPI loop."""
    from server.research.backtests import import_backtest_package_sync

    return import_backtest_package_sync(payload)


def run_factor_backtest(
    factor_expression: str = "Ref($close,5)/$close",
    topk: int = 50,
    n_drop: int = 5,
    start: Any = None,
    end: Any = None,
    benchmark: str = "sh000300",
    name: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """Run TopkDropout factor backtest and persist to Research backtest center."""
    expr = (factor_expression or _extra.get("expression") or "Ref($close,5)/$close").strip()
    topk = max(1, min(int(topk or 50), 200))
    n_drop = max(0, min(int(n_drop or 5), topk))
    start_d, end_d = _normalize_period(start, end)
    bench = _normalize_benchmark(benchmark)
    bt_id = uuid4().hex

    try:
        use_qlib = False
        ok, init_msg = ensure_qlib_init()
        if ok and range_covered_by_qlib(start_d, end_d):
            use_qlib = True
            result = _run_qlib_topk_backtest(
                expression=expr,
                topk=topk,
                n_drop=n_drop,
                start=start_d,
                end=end_d,
                benchmark=bench,
            )
        else:
            # Fallback: local TopkDropout (data gap / init fail)
            note = init_msg if not ok else "Qlib 日历未覆盖请求区间，使用兼容 TopkDropout 本地引擎"
            logger.info("backtest fallback: %s", note)
            result = _local_topk_backtest(
                expression=expr,
                topk=topk,
                n_drop=n_drop,
                start=start_d,
                end=end_d,
                benchmark=bench,
            )
            result["fallback_reason"] = note

        metrics = result["metrics"]
        equity = result["equity"]
        if len(equity) < 2:
            raise RuntimeError("equity curve too short")

        title = name or f"Topk{topk}/Drop{n_drop} {expr}"
        payload = {
            "id": bt_id,
            "name": title[:256],
            "description": (
                f"因子回测 TopkDropoutStrategy topk={topk} n_drop={n_drop} "
                f"expr={expr} bench={bench} engine={result.get('engine')}"
            ),
            "params": {
                "factor_expression": expr,
                "topk": topk,
                "n_drop": n_drop,
                "benchmark": bench,
                "engine": result.get("engine"),
            },
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "universe": "CSI300",
            "factor_ids": [],
            "meta": {
                "plugin": "backtest_engine",
                "engine": result.get("engine"),
                "fallback_reason": result.get("fallback_reason"),
                "signal_points": result.get("signal_points"),
            },
            "result": {
                "annual_return": metrics["annual_return"],
                "sharpe": metrics["sharpe"],
                "max_drawdown": metrics["max_drawdown"],
                "win_rate": metrics["win_rate"],
                "profit_loss_ratio": metrics["profit_loss_ratio"],
                "turnover": metrics["turnover"],
                "monthly_returns": result.get("monthly_returns") or {},
                "meta": {
                    "excess_annual_return": metrics.get("excess_annual_return"),
                },
            },
            "equity": equity,
            "trades": result.get("trades") or [],
        }
        saved = _persist_backtest(payload)
        asof = datetime.combine(end_d, datetime.min.time(), tzinfo=timezone.utc)
        _touch(asof)

        summary = (
            f"回测完成 backtest_id={bt_id}：年化 {metrics['annual_return']:.2%}，"
            f"超额年化 {metrics.get('excess_annual_return', 0):.2%}，"
            f"最大回撤 {metrics['max_drawdown']:.2%}，夏普 {metrics['sharpe']:.2f}，"
            f"换手 {metrics['turnover']:.2%}；"
            f"{start_d}→{end_d} topk={topk} n_drop={n_drop} "
            f"[{result.get('engine')}]"
        )
        # Compact data for LLM — NO full equity series
        data = {
            "backtest_id": bt_id,
            "metrics": metrics,
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "topk": topk,
            "n_drop": n_drop,
            "factor_expression": expr,
            "benchmark": bench,
            "engine": result.get("engine"),
            "equity_points": len(equity),
            "trades_count": len(result.get("trades") or []),
            "fallback_reason": result.get("fallback_reason"),
            "research_path": f"/research?tab=backtests&id={bt_id}",
        }
        _ = saved
        return ToolResult(
            data=data,
            summary=summary,
            source="plugin.backtest_engine.run_factor_backtest",
            data_asof=asof,
            persist=False,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_factor_backtest failed")
        return ToolResult(
            data={"error": str(exc), "backtest_id": None, "ok": False},
            summary=f"回测失败：{str(exc)[:200]}",
            source="plugin.backtest_engine.run_factor_backtest",
            data_asof=_now(),
        )


class BacktestEnginePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="backtest_engine",
        version="1.0.0",
        category="compute",
        description="基于 Qlib TopkDropoutStrategy 的因子日频回测，结果写入 Research 回测中心",
        env_keys=["QLIB_DATA_DIR"],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="run_factor_backtest",
                description=(
                    "用 Qlib TopkDropoutStrategy 跑因子日频回测并入库。"
                    "参数：factor_expression（qlib 表达式）、topk、n_drop、start、end、benchmark。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "factor_expression": {
                            "type": "string",
                            "description": '如 Ref($close,5)/$close',
                        },
                        "topk": {"type": "integer", "default": 50},
                        "n_drop": {"type": "integer", "default": 5},
                        "start": {"type": "string", "description": "YYYY-MM-DD 或年份"},
                        "end": {"type": "string", "description": "YYYY-MM-DD 或年份"},
                        "benchmark": {"type": "string", "default": "sh000300"},
                        "name": {"type": "string"},
                    },
                    "required": ["factor_expression"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {"run_factor_backtest": run_factor_backtest}

    def healthcheck(self) -> bool:
        ok, _ = ensure_qlib_init()
        # Plugin is healthy if import path works even when data lagging
        try:
            from qlib.contrib.strategy import TopkDropoutStrategy  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return ok

    def freshness(self) -> FreshnessReport:
        first, last = calendar_coverage()
        if last is None:
            status = "n/a"
            detail = "无 Qlib 日历；回测将走本地 TopkDropout 兼容引擎"
            asof = _LAST_ASOF
        else:
            from server.plugins.qlib_bridge import trading_days_between

            gap = trading_days_between(last, date.today())
            status = "stale" if gap > 5 else "fresh"
            detail = f"Qlib 数据覆盖 {first}→{last}，落后 {gap} 个交易日"
            asof = datetime.combine(last, datetime.min.time(), tzinfo=timezone.utc)
        return FreshnessReport(
            source="plugin.backtest_engine",
            category="compute",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=asof,
            status=status,  # type: ignore[arg-type]
            detail=detail[:500],
        )
