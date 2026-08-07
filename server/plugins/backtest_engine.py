"""backtest_engine — real Qlib TopkDropoutStrategy factor backtest (no mock/fallback).

Pipeline: ensure_qlib_init → data_coverage 校验 → TopkDropoutStrategy + backtest_daily
→ report_normal 指标 → persist Backtest* → return backtest_id.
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
from server.market.qlib_const import HS300_QLIB
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler
from server.plugins.qlib_bridge import calendar_coverage, ensure_qlib_init

logger = logging.getLogger(__name__)

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None

# A-share fee assumption (explicit in results / UI)
COMMISSION_RATE = 0.00025  # 万 2.5
COMMISSION_MIN = 5.0
STAMP_TAX_SELL = 0.0005  # 0.05% sell only
OPEN_COST = COMMISSION_RATE
CLOSE_COST = COMMISSION_RATE + STAMP_TAX_SELL  # commission + stamp on sell
COST_ASSUMPTIONS: dict[str, Any] = {
    "commission_rate": COMMISSION_RATE,
    "commission_min": COMMISSION_MIN,
    "stamp_tax_sell": STAMP_TAX_SELL,
    "open_cost": OPEN_COST,
    "close_cost": CLOSE_COST,
    "label_zh": "佣金万2.5（最低5元）+ 印花税0.05%（卖出）",
}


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
    if re.fullmatch(r"\d{4}", s):
        return date(int(s), 1, 1)
    if re.fullmatch(r"\d{4}-\d{2}", s):
        y, m = int(s[:4]), int(s[5:7])
        return date(y, m, 1)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return default or date.today()


def _normalize_benchmark(benchmark: str) -> str:
    b = (benchmark or "sh000300").strip().replace(".", "").lower()
    if b in ("csi300", "hs300", "000300", "sh000300"):
        return HS300_QLIB
    if b.isdigit():
        return f"SH{b}"
    if b.startswith("sh") or b.startswith("sz"):
        return b.upper()
    return b.upper()


def _normalize_period(start: Any, end: Any) -> tuple[date, date]:
    """Pure call params: omitted → latest trade day / end−2y (trading calendar)."""
    from server.research.date_window import resolve_research_window

    return resolve_research_window(start, end)


def _risk_metric(df: pd.DataFrame | None, key: str, default: float = 0.0) -> float:
    if df is None or getattr(df, "empty", True):
        return default
    try:
        ser = df["risk"] if "risk" in df.columns else df.iloc[:, 0]
        if key in ser.index:
            return float(ser.loc[key])
        for idx in ser.index:
            if str(idx).lower() == key.lower():
                return float(ser.loc[idx])
    except Exception:  # noqa: BLE001
        return default
    return default


def _assert_coverage(start: date, end: date) -> tuple[date, date]:
    from server.market.qlib_benchmark import coverage_bounds

    first, last = coverage_bounds()
    if first is None or last is None:
        raise RuntimeError("Qlib 数据覆盖未知：请先运行 scripts/qlib_data_build.py --full")
    if end > last:
        raise RuntimeError(
            f"回测区间超出数据覆盖：数据仅覆盖至 {last.isoformat()}（请求结束日 {end.isoformat()}）"
        )
    if start < first:
        raise RuntimeError(
            f"回测区间超出数据覆盖：数据起始于 {first.isoformat()}（请求开始日 {start.isoformat()}）"
        )
    if start > end:
        raise RuntimeError("开始日晚于结束日")
    return first, last


def _clamp_end_for_qlib_calendar(start: date, end: date) -> tuple[date, date | None]:
    """Avoid Qlib TradeCalendarManager.get_step_time IndexError (qlib#2278).

    When end_time is the last bar of Cal.calendar(future=True) (self-built data
    often has no future extension), the final step peeks calendar[end_index+1]
    and crashes with ``index N out of bounds for size N``. Clamp end to the
    previous trading day.
    """
    from server.research.date_window import load_trading_calendar

    cal = load_trading_calendar()
    if len(cal) < 2:
        # Weekday fallback when calendar unavailable
        if end.weekday() >= 5:
            d = end
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            end = d
        prev = end - timedelta(days=1)
        while prev.weekday() >= 5:
            prev -= timedelta(days=1)
        if prev < start:
            raise RuntimeError("回测区间过短：Qlib 需结束日至少早于数据末日 1 个交易日")
        return prev, end

    last = cal[-1]
    # Also clamp if end equals or is after last calendar bar
    if end >= last:
        prev = cal[-2]
        if prev < start:
            raise RuntimeError(
                f"回测区间过短：数据末日为 {last.isoformat()}，"
                "Qlib 要求结束日至少早 1 个交易日"
            )
        return prev, end
    return end, None


def _validate_expression(expression: str, instruments: list[str], start: date, end: date) -> None:
    expr = (expression or "").strip()
    if not expr:
        raise RuntimeError("因子表达式为空")
    if "$" not in expr and not re.search(r"[A-Za-z_]+\(", expr):
        raise RuntimeError(f"表达式疑似非法（缺少字段/算子）: {expr!r}")
    from qlib.data import D

    probe = instruments[: min(8, len(instruments))]
    buf = start - timedelta(days=40)
    try:
        df = D.features(
            probe,
            [expr],
            start_time=buf.isoformat(),
            end_time=end.isoformat(),
        )
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"表达式求值失败: {expr!r} — {exc}") from exc
    if df is None or df.empty:
        raise RuntimeError(f"表达式无有效输出: {expr!r}")


def _build_signal_from_expression(
    expression: str,
    start: date,
    end: date,
    instruments: list[str],
) -> pd.Series:
    from qlib.data import D

    buf_start = start - timedelta(days=60)
    df = D.features(
        instruments,
        [expression],
        start_time=buf_start.isoformat(),
        end_time=end.isoformat(),
    )
    if df is None or df.empty:
        raise RuntimeError(f"D.features empty for expression={expression!r}")
    ser = df.iloc[:, 0].copy()
    ser.name = "score"
    if isinstance(ser.index, pd.MultiIndex):
        names = [str(n).lower() if n is not None else "" for n in (ser.index.names or [])]
        if "datetime" in names:
            dt_lvl = names.index("datetime")
            mask = (ser.index.get_level_values(dt_lvl) >= pd.Timestamp(start)) & (
                ser.index.get_level_values(dt_lvl) <= pd.Timestamp(end)
            )
            ser = ser.loc[mask]
        else:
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
    if len(trades) > 2000:
        trades = trades[:1000] + trades[-1000:]
    return trades


def _equity_from_report(
    report: pd.DataFrame,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (strategy equity, benchmark equity) both starting at 1.0."""
    if report is None or report.empty:
        return [], []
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
        return [], []

    if "bench" in report.columns:
        bench_curve = (1.0 + report["bench"].astype(float).fillna(0.0)).cumprod()
    else:
        bench_curve = pd.Series(1.0, index=curve.index)

    curve = curve / float(curve.iloc[0] or 1.0)
    bench_curve = bench_curve / float(bench_curve.iloc[0] or 1.0)

    peak = curve.cummax()
    dd = curve / peak - 1.0
    equity: list[dict[str, Any]] = []
    bench: list[dict[str, Any]] = []
    for idx, val in curve.items():
        d = str(pd.Timestamp(idx).date())
        equity.append(
            {
                "date": d,
                "equity": round(float(val), 6),
                "drawdown": round(float(dd.loc[idx]), 6),
            }
        )
        bench.append({"date": d, "equity": round(float(bench_curve.loc[idx]), 6)})
    return equity, bench


def _monthly_returns(equity: list[dict[str, Any]]) -> dict[str, list[float]]:
    if not equity:
        return {}
    s = pd.Series({pd.Timestamp(p["date"]): float(p["equity"]) for p in equity}).sort_index()
    if len(s) < 2:
        return {}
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
    mean = _risk_metric(abs_risk, "mean")
    std = _risk_metric(abs_risk, "std")
    sharpe = (mean / std) * math.sqrt(252) if std > 1e-12 else 0.0
    volatility = float(std * math.sqrt(252)) if std > 0 else 0.0
    max_dd = abs(_risk_metric(abs_risk, "max_drawdown"))
    turnover = float(report["turnover"].astype(float).mean()) if "turnover" in report.columns else 0.0
    win_rate = float((net > 0).mean()) if len(net) else 0.0
    gains = float(net[net > 0].sum())
    losses = float(abs(net[net < 0].sum()))
    pl_ratio = float(gains / losses) if losses > 1e-12 else 0.0
    return {
        "annual_return": round(annual, 6),
        "excess_annual_return": round(excess_annual, 6),
        "sharpe": round(float(sharpe), 6),
        "max_drawdown": round(float(max_dd), 6),
        "volatility": round(volatility, 6),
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
    instruments: list[str],
) -> dict[str, Any]:
    ok, msg = ensure_qlib_init()
    if not ok:
        raise RuntimeError(f"qlib init failed: {msg}")

    from server.market.qlib_benchmark import ensure_hs300_benchmark

    bench_info = ensure_hs300_benchmark()
    if not bench_info.get("ok") and benchmark == HS300_QLIB:
        raise RuntimeError(f"沪深300基准不可用：{bench_info.get('error')}")

    from qlib.contrib.evaluate import backtest_daily
    from qlib.contrib.strategy import TopkDropoutStrategy

    signal = _build_signal_from_expression(expression, start, end, instruments)
    strategy = TopkDropoutStrategy(signal=signal, topk=topk, n_drop=n_drop)
    report_normal, positions_normal = backtest_daily(
        start_time=start.isoformat(),
        end_time=end.isoformat(),
        strategy=strategy,
        account=100_000_000,
        benchmark=benchmark,
        exchange_kwargs={
            "freq": "day",
            "codes": instruments,
            "limit_threshold": 0.095,
            "deal_price": "close",
            "open_cost": OPEN_COST,
            "close_cost": CLOSE_COST,
            "min_cost": COMMISSION_MIN,
        },
    )
    if report_normal is None or getattr(report_normal, "empty", True):
        raise RuntimeError("empty report_normal")

    metrics = _metrics_from_report(report_normal)
    equity, bench_equity = _equity_from_report(report_normal)
    trades = _parse_positions(positions_normal)
    return {
        "engine": "qlib.TopkDropoutStrategy",
        "metrics": metrics,
        "equity": equity,
        "benchmark_equity": bench_equity,
        "trades": trades,
        "monthly_returns": _monthly_returns(equity),
        "signal_points": int(len(signal)),
        "universe_size": len(instruments),
        "cost_assumptions": dict(COST_ASSUMPTIONS),
    }


def _persist_backtest(payload: dict[str, Any]) -> dict[str, Any]:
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
    universe: str = "csi300",
    **_extra: Any,
) -> ToolResult:
    """Run real Qlib TopkDropout factor backtest and persist to Research backtest center."""
    expr = (factor_expression or _extra.get("expression") or "").strip()
    if not expr:
        return ToolResult(
            data={"error": "factor_expression required", "ok": False},
            summary="回测失败：缺少因子表达式",
            source="plugin.backtest_engine.run_factor_backtest",
            data_asof=_now(),
        )

    topk = max(1, int(topk or 50))
    n_drop = max(0, min(int(n_drop or 5), topk))
    start_d, end_d = _normalize_period(start, end)
    bench = _normalize_benchmark(benchmark)
    uni = (universe or _extra.get("universe") or "csi300").strip() or "csi300"
    bt_id = uuid4().hex

    try:
        ok, init_msg = ensure_qlib_init()
        if not ok:
            raise RuntimeError(f"qlib 初始化失败: {init_msg}")

        _assert_coverage(start_d, end_d)
        end_d, end_clamped_from = _clamp_end_for_qlib_calendar(start_d, end_d)
        if end_clamped_from is not None:
            logger.info(
                "backtest end clamped for qlib calendar boundary: %s → %s",
                end_clamped_from.isoformat(),
                end_d.isoformat(),
            )
        from server.market.qlib_benchmark import resolve_backtest_instruments

        instruments = resolve_backtest_instruments(uni)
        if not instruments:
            raise RuntimeError(f"股票池为空（universe={uni}）")
        if topk > len(instruments):
            raise RuntimeError(
                f"topk={topk} 超过股票池大小 {len(instruments)}（universe={uni}）"
            )

        _validate_expression(expr, instruments, start_d, end_d)

        result = _run_qlib_topk_backtest(
            expression=expr,
            topk=topk,
            n_drop=n_drop,
            start=start_d,
            end=end_d,
            benchmark=bench,
            instruments=instruments,
        )

        metrics = result["metrics"]
        equity = result["equity"]
        if len(equity) < 2:
            raise RuntimeError("equity curve too short")

        title = name or f"Topk{topk}/Drop{n_drop} {expr}"
        meta_block: dict[str, Any] = {
            "plugin": "backtest_engine",
            "engine": result.get("engine"),
            "signal_points": result.get("signal_points"),
            "universe_size": result.get("universe_size"),
            "cost_assumptions": result.get("cost_assumptions"),
            "benchmark_equity": result.get("benchmark_equity") or [],
            "end_clamped_from": end_clamped_from.isoformat() if end_clamped_from else None,
        }
        if title.startswith("acc-"):
            meta_block["category"] = "engine_acceptance"
        payload = {
            "id": bt_id,
            "name": title[:256],
            "description": (
                f"因子回测 TopkDropoutStrategy topk={topk} n_drop={n_drop} "
                f"expr={expr} bench={bench} engine={result.get('engine')} "
                f"fee={COST_ASSUMPTIONS['label_zh']}"
            ),
            "params": {
                "factor_expression": expr,
                "topk": topk,
                "n_drop": n_drop,
                "benchmark": bench,
                "universe": uni,
                "engine": result.get("engine"),
                "cost_assumptions": result.get("cost_assumptions"),
            },
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "universe": uni.upper() if uni.lower() == "csi300" else uni,
            "factor_ids": [],
            "meta": meta_block,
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
                    "volatility": metrics.get("volatility"),
                    "cost_assumptions": result.get("cost_assumptions"),
                },
            },
            "equity": equity,
            "trades": result.get("trades") or [],
        }
        _persist_backtest(payload)
        asof = datetime.combine(end_d, datetime.min.time(), tzinfo=timezone.utc)
        _touch(asof)

        summary = (
            f"回测完成 backtest_id={bt_id}：年化 {metrics['annual_return']:.2%}，"
            f"超额年化 {metrics.get('excess_annual_return', 0):.2%}，"
            f"最大回撤 {metrics['max_drawdown']:.2%}，夏普 {metrics['sharpe']:.2f}，"
            f"波动 {metrics.get('volatility', 0):.2%}，换手 {metrics['turnover']:.2%}；"
            f"{start_d}→{end_d} topk={topk} n_drop={n_drop} "
            f"[{result.get('engine')}] 费用：{COST_ASSUMPTIONS['label_zh']}"
        )
        data = {
            "backtest_id": bt_id,
            "ok": True,
            "metrics": metrics,
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "topk": topk,
            "n_drop": n_drop,
            "factor_expression": expr,
            "benchmark": bench,
            "universe": uni,
            "universe_size": result.get("universe_size"),
            "engine": result.get("engine"),
            "equity_points": len(equity),
            "trades_count": len(result.get("trades") or []),
            "cost_assumptions": result.get("cost_assumptions"),
            "research_path": f"/research?tab=backtests&id={bt_id}",
        }
        return ToolResult(
            data=data,
            summary=summary,
            source="plugin.backtest_engine.run_factor_backtest",
            data_asof=asof,
            persist=False,
        )
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "数据" in msg or "表达式" in msg or "topk" in msg or "股票池" in msg:
            logger.warning("run_factor_backtest rejected: %s", msg)
        else:
            logger.exception("run_factor_backtest failed")
        return ToolResult(
            data={"error": msg, "backtest_id": None, "ok": False},
            summary=f"回测失败：{msg[:240]}",
            source="plugin.backtest_engine.run_factor_backtest",
            data_asof=_now(),
        )


class BacktestEnginePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="backtest_engine",
        version="1.1.0",
        category="compute",
        description="真实 Qlib TopkDropoutStrategy 因子日频回测（无 synthetic fallback）",
        env_keys=["QLIB_DATA_DIR"],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="run_factor_backtest",
                description=(
                    "用 Qlib TopkDropoutStrategy 跑真实因子日频回测并入库。"
                    "参数：factor_expression、topk、n_drop、start、end、benchmark。"
                    "start/end 为调用参数（无 .env）；省略时 end=最近交易日、start=end 前推 2 年（交易日历）。"
                    "区间必须在 Qlib 数据覆盖内；费用=佣金万2.5最低5元+印花税0.05%卖出。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "factor_expression": {
                            "type": "string",
                            "description": "qlib 表达式，如 Ref($close,5)/$close",
                        },
                        "topk": {"type": "integer", "default": 50},
                        "n_drop": {"type": "integer", "default": 5},
                        "start": {
                            "type": "string",
                            "description": "YYYY-MM-DD 或年份；省略则按交易日历默认",
                        },
                        "end": {
                            "type": "string",
                            "description": "YYYY-MM-DD 或年份；省略则最近交易日",
                        },
                        "benchmark": {"type": "string", "default": "sh000300"},
                        "universe": {"type": "string", "default": "csi300"},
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
        try:
            from qlib.contrib.strategy import TopkDropoutStrategy  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return ok

    def freshness(self) -> FreshnessReport:
        first, last = calendar_coverage()
        if last is None:
            status = "down"
            detail = "无 Qlib 日历；真实回测不可用（已禁用 mock fallback）"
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
