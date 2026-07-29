#!/usr/bin/env python3
"""Trade-level post-mortem for signal replay runs (analysis only, no strategy changes).

Usage:
  uv run python scripts/trade_postmortem.py --run-id 588dc40c2f6c442b --baseline-run-id a54cb23989974775acfa2cd611863ed1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

ROOT = Path(__file__).resolve().parents[1]

RUN_ID_TARGET = "588dc40c2f6c442b82fa55b27cc95ef7"
RUN_ID_BASELINE = "a54cb23989974775acfa2cd611863ed1"
HS300 = "000300"


def _pct(a: float, b: float) -> float | None:
    if b == 0:
        return None
    return (a - b) / b * 100.0


def _stats(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"n": 0}
    return {
        "n": len(vals),
        "mean": round(statistics.mean(vals), 4),
        "median": round(statistics.median(vals), 4),
        "min": round(min(vals), 4),
        "max": round(max(vals), 4),
        "pct_negative": round(sum(1 for v in vals if v < 0) / len(vals) * 100, 2),
    }


def _index_regime_at(
    entry_d: date,
    index_closes: dict[str, float],
    window: int = 20,
) -> dict[str, Any]:
    prior = sorted(d for d in index_closes if d < entry_d.isoformat())
    if len(prior) < window:
        return {"regime": "unknown", "index_close": None, "index_ma": None}
    latest_key = prior[-1]
    close = float(index_closes[latest_key])
    ma = sum(float(index_closes[k]) for k in prior[-window:]) / window
    return {
        "regime": "above_ma20" if close >= ma else "below_ma20",
        "index_date": latest_key,
        "index_close": round(close, 4),
        "index_ma20": round(ma, 4),
        "index_vs_ma_pct": round((close / ma - 1) * 100, 4) if ma else None,
    }


async def _load_run_meta(run_id: str) -> dict[str, Any]:
    from server.storage.db import get_session_factory

    gf = get_session_factory()
    async with gf() as db:
        row = (
            await db.execute(
                text("SELECT id, params, summary, status FROM signal_replay_runs WHERE id = :id"),
                {"id": run_id},
            )
        ).one_or_none()
    if row is None:
        raise SystemExit(f"run not found: {run_id}")
    return {"id": row.id, "params": row.params or {}, "summary": row.summary or {}, "status": row.status}


async def _load_daily_trades(run_id: str) -> list[dict[str, Any]]:
    from server.storage.db import get_session_factory
    from server.storage.models import SignalReplayDaily

    gf = get_session_factory()
    async with gf() as db:
        rows = (
            await db.execute(
                select(SignalReplayDaily)
                .where(SignalReplayDaily.run_id == run_id)
                .order_by(SignalReplayDaily.trade_date)
            )
        ).scalars().all()
    return [
        {
            "trade_date": r.trade_date.isoformat(),
            "trades": list(r.trades or []),
            "pool": list(r.pool or []),
            "meta": dict(r.meta or {}),
        }
        for r in rows
    ]


async def _load_stock_closes(symbols: set[str], dates: set[date]) -> dict[str, dict[str, float]]:
    from server.storage.db import get_session_factory
    from server.storage.models import StockDaily

    if not symbols or not dates:
        return {}
    gf = get_session_factory()
    async with gf() as db:
        rows = (
            await db.execute(
                select(StockDaily.symbol, StockDaily.trade_date, StockDaily.close, StockDaily.industry).where(
                    StockDaily.symbol.in_(sorted(symbols)),
                    StockDaily.trade_date.in_(sorted(dates)),
                )
            )
        ).all()
    out: dict[str, dict[str, Any]] = {}
    for sym, td, close, industry in rows:
        key = td.isoformat()
        out.setdefault(sym, {})[key] = {"close": float(close) if close else None, "industry": industry or ""}
    return out


async def _load_index_closes(start: date, end: date, lookback: int = 120) -> dict[str, float]:
    from server.market.symbol_sources import normalize_symbol
    from server.storage.db import get_session_factory
    from server.storage.models import StockDaily
    from server.trading.engine import HS300_SYMBOL
    from server.trading.signal_replay import trading_days_between

    load_start = start - timedelta(days=lookback)
    cal = trading_days_between(load_start, end)
    sym = normalize_symbol(HS300_SYMBOL)
    gf = get_session_factory()
    async with gf() as db:
        rows = (
            await db.execute(
                select(StockDaily.trade_date, StockDaily.close).where(
                    StockDaily.symbol == sym,
                    StockDaily.trade_date.in_(cal),
                    StockDaily.close.isnot(None),
                )
            )
        ).all()
    return {td.isoformat(): float(c) for td, c in rows}


def _extract_closed_trades(daily: list[dict[str, Any]]) -> list[dict[str, Any]]:
    closed: list[dict[str, Any]] = []
    for row in daily:
        for tr in row.get("trades") or []:
            if tr.get("side") == "sell" and tr.get("ret_pct") is not None:
                closed.append(
                    {
                        **tr,
                        "exit_date": row["trade_date"],
                        "exit_price": tr.get("price"),
                        "exit_reason": tr.get("reason"),
                    }
                )
    return closed


def _build_calendar(daily: list[dict[str, Any]]) -> list[date]:
    return [date.fromisoformat(r["trade_date"]) for r in daily]


def _next_trading_day(cal: list[date], d: date) -> date | None:
    for i, td in enumerate(cal):
        if td == d and i + 1 < len(cal):
            return cal[i + 1]
    return None


def _prev_trading_day(cal: list[date], d: date) -> date | None:
    for i, td in enumerate(cal):
        if td == d and i > 0:
            return cal[i - 1]
    return None


def _composite_at_entry(sym: str, entry_d: date, top_k: int = 4) -> dict[str, Any]:
    from server.research.composite import rank_by_composite

    comp = rank_by_composite(as_of=entry_d, top_n=max(20, top_k * 3), universe="CSI300")
    if not comp.get("ok"):
        return {"composite_score": None, "composite_rank": None, "contributions": [], "composite_ok": False}
    long_list = comp.get("long") or []
    for it in long_list:
        if it.get("symbol") == sym:
            return {
                "composite_score": it.get("score"),
                "composite_rank": it.get("rank"),
                "contributions": it.get("contributions") or [],
                "composite_ok": True,
            }
    # not in top — find rank if in full list or mark missing
    return {"composite_score": None, "composite_rank": None, "contributions": [], "composite_ok": True, "in_top": False}


def enrich_trades(
    closed: list[dict[str, Any]],
    *,
    daily: list[dict[str, Any]],
    stock_data: dict[str, dict[str, Any]],
    index_closes: dict[str, float],
    top_k: int,
    with_composite: bool = True,
) -> list[dict[str, Any]]:
    cal = _build_calendar(daily)
    pool_by_day = {r["trade_date"]: set(r.get("pool") or []) for r in daily}
    enriched: list[dict[str, Any]] = []

    for tr in closed:
        sym = tr["symbol"]
        entry_d = date.fromisoformat(str(tr["entry_date"]))
        exit_d = date.fromisoformat(str(tr["exit_date"]))
        entry_price = float(tr["entry_price"])
        entry_key = entry_d.isoformat()
        prev_d = _prev_trading_day(cal, entry_d)
        next_d = _next_trading_day(cal, entry_d)

        prev_close = None
        if prev_d:
            prev_close = (stock_data.get(sym) or {}).get(prev_d.isoformat(), {}).get("close")
        entry_close = (stock_data.get(sym) or {}).get(entry_key, {}).get("close")
        industry = (stock_data.get(sym) or {}).get(entry_key, {}).get("industry") or ""

        # Replay executes at same-day close; signal_date = entry_date.
        # "Entry gap" = day return on signal/entry day (close vs prior close).
        entry_day_move = _pct(entry_price, prev_close) if prev_close else None

        first_day_ret = None
        if next_d:
            nd_close = (stock_data.get(sym) or {}).get(next_d.isoformat(), {}).get("close")
            if nd_close:
                first_day_ret = _pct(nd_close, entry_price)

        regime = _index_regime_at(entry_d, index_closes, window=20)
        comp = _composite_at_entry(sym, entry_d, top_k=top_k) if with_composite else {}

        enriched.append(
            {
                "symbol": sym,
                "industry": industry,
                "signal_date": entry_key,
                "entry_date": entry_key,
                "entry_price": entry_price,
                "exit_date": exit_d.isoformat(),
                "exit_price": float(tr.get("exit_price") or tr.get("price") or 0),
                "exit_reason": tr.get("exit_reason"),
                "ret_pct": float(tr["ret_pct"]),
                "hold_days": int(tr.get("hold_days") or 0),
                "entry_day_move_pct": round(entry_day_move, 4) if entry_day_move is not None else None,
                "first_day_ret_pct": round(first_day_ret, 4) if first_day_ret is not None else None,
                "in_pool": sym in pool_by_day.get(entry_key, set()),
                **regime,
                **comp,
            }
        )
    return enriched


def _group_compare(trades: list[dict[str, Any]], reason: str) -> dict[str, Any]:
    subset = [t for t in trades if t.get("exit_reason") == reason]
    return {
        "count": len(subset),
        "entry_day_move": _stats([t["entry_day_move_pct"] for t in subset if t.get("entry_day_move_pct") is not None]),
        "first_day_ret": _stats([t["first_day_ret_pct"] for t in subset if t.get("first_day_ret_pct") is not None]),
        "composite_rank": _stats([float(t["composite_rank"]) for t in subset if t.get("composite_rank") is not None]),
        "composite_score": _stats([float(t["composite_score"]) for t in subset if t.get("composite_score") is not None]),
        "hold_days": _stats([float(t["hold_days"]) for t in subset]),
        "ret_pct": _stats([float(t["ret_pct"]) for t in subset]),
    }


def _factor_attribution(trades: list[dict[str, Any]], reason: str) -> list[dict[str, Any]]:
    subset = [t for t in trades if t.get("exit_reason") == reason]
    sums: dict[str, list[float]] = defaultdict(list)
    for t in subset:
        for c in t.get("contributions") or []:
            name = str(c.get("name") or c.get("factor_id") or "?")
            contrib = float(c.get("contrib") or 0)
            sums[name].append(contrib)
    rows = []
    for name, vals in sums.items():
        rows.append({"factor": name, "mean_contrib": round(statistics.mean(vals), 4), "n": len(vals)})
    rows.sort(key=lambda x: x["mean_contrib"], reverse=True)
    return rows


def _compare_runs_extra(target: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> dict[str, Any]:
    def key(t: dict) -> tuple:
        return (t["symbol"], t["entry_date"])

    t_keys = {key(t) for t in target}
    b_keys = {key(t) for t in baseline}
    extra = [t for t in target if key(t) not in b_keys]
    shared = [t for t in target if key(t) in b_keys]
    only_base = [t for t in baseline if key(t) not in t_keys]
    return {
        "target_closed": len(target),
        "baseline_closed": len(baseline),
        "extra_in_target": len(extra),
        "shared": len(shared),
        "only_baseline": len(only_base),
        "extra_trades_ret": _stats([float(t["ret_pct"]) for t in extra]),
        "shared_ret_target": _stats([float(t["ret_pct"]) for t in shared]),
        "baseline_only_ret": _stats([float(t["ret_pct"]) for t in only_base]),
        "extra_exit_reasons": dict(Counter(t["exit_reason"] for t in extra)),
    }


def _industry_concentration(trades: list[dict[str, Any]], reason: str) -> list[dict[str, Any]]:
    subset = [t for t in trades if t.get("exit_reason") == reason and t.get("industry")]
    total = len(subset)
    if not total:
        return []
    cnt = Counter(t["industry"] for t in subset)
    rows = [{"industry": k, "count": v, "pct": round(v / total * 100, 2)} for k, v in cnt.most_common()]
    return rows


def _regime_stop_analysis(trades: list[dict[str, Any]]) -> dict[str, Any]:
    stops = [t for t in trades if t.get("exit_reason") == "stop_loss"]
    by_regime = Counter(t.get("regime") or "unknown" for t in stops)
    all_trades = Counter(t.get("regime") or "unknown" for t in trades)
    immediate = [t for t in stops if int(t.get("hold_days") or 0) <= 1]
    return {
        "stop_loss_total": len(stops),
        "stop_loss_pct_of_all": round(len(stops) / len(trades) * 100, 2) if trades else 0,
        "stop_loss_by_regime": dict(by_regime),
        "all_trades_by_regime": dict(all_trades),
        "stop_loss_hold_days_le1": len(immediate),
        "stop_loss_hold_days_le1_pct": round(len(immediate) / len(stops) * 100, 2) if stops else 0,
        "immediate_stop_first_day_neg_pct": round(
            sum(1 for t in immediate if (t.get("first_day_ret_pct") or 0) < 0)
            / max(1, len([t for t in immediate if t.get("first_day_ret_pct") is not None]))
            * 100,
            2,
        ),
    }


def render_markdown(report: dict[str, Any]) -> str:
    r = report
    meta = r["target_run"]
    p = meta["params"]
    ts = (meta.get("summary") or {}).get("trade_stats") or {}
    lines = [
        "# 亏损交易逐笔尸检报告",
        "",
        f"**分析对象 run_id**: `{r['run_id']}`",
        f"**基准 run_id**: `{r['baseline_run_id']}`（报告中注明窗口差异）",
        "",
        "## 0. 数据说明（M1）",
        "",
        "| 字段 | 来源 | 说明 |",
        "|------|------|------|",
        "| signal_date | 推导 | 回放 rule_based 为**当日收盘成交**，signal_date = entry_date |",
        "| entry_date / entry_price | trades JSONB | 已持久化 |",
        "| exit_* / hold_days / ret_pct | trades JSONB | 已持久化 |",
        "| composite 得分/排名 | 复算 | `rank_by_composite(as_of=entry_date)` |",
        "| 行业 | stock_daily.industry | 入场日 |",
        "| 指数 regime | 复算 | HS300 收盘 vs MA20（PIT：仅用 entry 日前数据） |",
        "",
        f"- 窗口: {p.get('start')} → {p.get('end')}",
        f"- 参数: top_k={p.get('top_k')}, market_filter={p.get('market_filter')}, "
        f"stop={p.get('stop_loss_pct')}%, take_profit={p.get('take_profit_pct')}%",
        f"- 平仓 {ts.get('closed_trades')} 笔, 胜率 {float(ts.get('win_rate') or 0)*100:.1f}%, "
        f"盈亏比 {ts.get('payoff_ratio')}, 期望 {float(ts.get('expectancy_pct') or 0):.2f}%, "
        f"超额 {float((meta.get('summary') or {}).get('excess_cumulative') or 0)*100:.2f}%",
        f"- 退出分布: {ts.get('exit_reason_dist')}",
        "",
        "**产量/字段缺口**: 历史 run 未存 composite 排名，本报告通过复算补齐；未改策略逻辑。",
        "",
        "## 1. 入场质量（M2）",
        "",
        "### 1.1 入场日相对昨收涨幅（追涨/杀跌）",
        "",
        "定义: `(entry_price - prev_close) / prev_close`，entry 为 signal 日收盘价。",
        "",
        f"| 分组 | n | 均值% | 中位% | 负向占比% |",
        f"|------|---|-------|-------|-----------|",
    ]
    for label, key in [("全部", "all"), ("stop_loss", "stop_loss"), ("take_profit", "take_profit")]:
        st = r["entry_quality"][key]["entry_day_move"]
        lines.append(
            f"| {label} | {st.get('n',0)} | {st.get('mean','—')} | {st.get('median','—')} | {st.get('pct_negative','—')} |"
        )
    lines += [
        "",
        "### 1.2 入场后首日收益（T+1 收盘 vs 入场价）",
        "",
        f"| 分组 | n | 均值% | 中位% | 负向占比% |",
        f"|------|---|-------|-------|-----------|",
    ]
    for label, key in [("全部", "all"), ("stop_loss", "stop_loss"), ("take_profit", "take_profit")]:
        st = r["entry_quality"][key]["first_day_ret"]
        lines.append(
            f"| {label} | {st.get('n',0)} | {st.get('mean','—')} | {st.get('median','—')} | {st.get('pct_negative','—')} |"
        )
    lines += [
        "",
        "### 1.3 stop_loss vs take_profit 对比",
        "",
        "```json",
        json.dumps(
            {
                "stop_loss": r["entry_quality"]["stop_loss"],
                "take_profit": r["entry_quality"]["take_profit"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "```",
        "",
        "### 1.4 市场环境：入场日 HS300 vs MA20（M2.4 必答）",
        "",
        "```json",
        json.dumps(r["regime_analysis"], ensure_ascii=False, indent=2),
        "```",
        "",
        f"**结论**: 止损 {r['regime_analysis']['stop_loss_total']} 笔中，"
        f"MA20 下方入场 {r['regime_analysis']['stop_loss_by_regime'].get('below_ma20', 0)} 笔，"
        f"上方 {r['regime_analysis']['stop_loss_by_regime'].get('above_ma20', 0)} 笔。"
        f" 全部交易 MA20 下方入场占比 "
        f"{round(r['regime_analysis']['all_trades_by_regime'].get('below_ma20', 0) / max(1, len(r['trades'])) * 100, 1)}%。",
        "",
        "## 2. 结构性归因（M3）",
        "",
        "### 2.1 止损行业集中度",
        "",
    ]
    for row in r["stop_industry"][:10]:
        lines.append(f"- {row['industry']}: {row['count']} ({row['pct']}%)")
    lines += [
        "",
        "### 2.2 因子贡献（composite 子因子均值）",
        "",
        "**stop_loss Top 因子:**",
    ]
    for row in r["factor_stop"][:8]:
        lines.append(f"- {row['factor']}: mean_contrib={row['mean_contrib']} (n={row['n']})")
    lines += ["", "**take_profit Top 因子:**"]
    for row in r["factor_win"][:8]:
        lines.append(f"- {row['factor']}: mean_contrib={row['mean_contrib']} (n={row['n']})")
    lines += [
        "",
        "### 2.3 与基准 run 对比（交易频率假设）",
        "",
        f"⚠ 基准 run 窗口 `{r['baseline_note']['window']}`，与目标 90 天窗口**不完全相同**，对比为近似验证。",
        "",
        "```json",
        json.dumps(r["run_compare"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 3. 核心结论（M4）",
        "",
    ]
    for i, c in enumerate(r["conclusions"], 1):
        lines.append(f"### 结论 {i}: {c['title']}")
        lines.append("")
        lines.append(c["body"])
        lines.append("")
        lines.append("**证据:** " + c["evidence"])
        lines.append("")
    lines += ["## 4. 改进建议（由人排序）", ""]
    for item in r["recommendations"]:
        lines.append(f"- **{item['item']}** — 预期影响: {item['impact']} | 验证: {item['verify']}")
    lines += [
        "",
        "## 5. 复现",
        "",
        f"```powershell",
        f"uv run python scripts/trade_postmortem.py --run-id {r['run_id']} --baseline-run-id {r['baseline_run_id']}",
        f"```",
        "",
    ]
    return "\n".join(lines)


def _build_conclusions(report: dict[str, Any]) -> list[dict[str, str]]:
    eq = report["entry_quality"]
    reg = report["regime_analysis"]
    cmp_ = report["run_compare"]
    stop_fd = eq["stop_loss"]["first_day_ret"]
    win_fd = eq["take_profit"]["first_day_ret"]
    stop_move = eq["stop_loss"]["entry_day_move"]

    conclusions: list[dict[str, str]] = []

    # Primary cause ranking
    causes = []
    if stop_fd.get("n") and stop_fd.get("pct_negative", 0) >= 60:
        causes.append(
            (
                1,
                "入场后首日即浮亏",
                f"stop_loss 首日收益负向占比 {stop_fd.get('pct_negative')}%，均值 {stop_fd.get('mean')}%，"
                f"说明大量止损并非「追高超买」而是进场后短期价格继续不利。",
            )
        )
    if stop_move.get("mean") and float(stop_move.get("mean") or 0) > 1.0:
        causes.append(
            (
                2,
                "信号日追涨",
                f"stop_loss 组入场日相对昨收平均涨幅 {stop_move.get('mean')}%。",
            )
        )
    top_ind = report["stop_industry"][:2]
    if top_ind and top_ind[0].get("pct", 0) >= 25:
        causes.append(
            (
                3,
                "行业集中",
                f"止损 Top 行业 {top_ind[0]['industry']} 占 {top_ind[0]['pct']}%。",
            )
        )
    causes.sort(key=lambda x: x[0])
    primary = " > ".join(c[1] for c in causes) if causes else "样本内差异不显著"
    conclusions.append(
        {
            "title": "止损高发主因（按证据排序）",
            "body": primary,
            "evidence": json.dumps(
                {
                    "stop_first_day": stop_fd,
                    "stop_entry_day_move": stop_move,
                    "stop_industry_top3": report["stop_industry"][:3],
                    "exit_dist": (report["target_run"].get("summary") or {}).get("trade_stats", {}).get(
                        "exit_reason_dist"
                    ),
                },
                ensure_ascii=False,
            ),
        }
    )

    below = reg["stop_loss_by_regime"].get("below_ma20", 0)
    above = reg["stop_loss_by_regime"].get("above_ma20", 0)
    mf = (report["target_run"].get("params") or {}).get("market_filter")
    conclusions.append(
        {
            "title": "regime filter 在本窗口的预期拦截效果",
            "body": (
                f"本 run 已启用 market_filter={mf}。"
                f"止损中 MA20 下方入场 {below} 笔、上方 {above} 笔；"
                f"hold≤1 天即止损 {reg.get('stop_loss_hold_days_le1')} 笔 ({reg.get('stop_loss_hold_days_le1_pct')}%)。"
                + (
                    " 几乎全部入场发生在 MA20 上方，说明 filter 已放行；止损主因是入场后个股/市场回调，而非在均线下方抄底。"
                    if below == 0 and above > 0
                    else " 部分止损发生在 MA20 下方时段，regime filter 若更严格可能拦截。"
                )
            ),
            "evidence": json.dumps(reg, ensure_ascii=False),
        }
    )

    extra_n = cmp_.get("extra_in_target", 0)
    extra_ret = cmp_.get("extra_trades_ret", {})
    conclusions.append(
        {
            "title": "多出交易的质量",
            "body": (
                f"目标 run 比基准多 {extra_n} 笔（{cmp_.get('target_closed')} vs {cmp_.get('baseline_closed')}）。"
                f"多出的交易平均收益 {extra_ret.get('mean')}%，"
                f"退出原因分布 {cmp_.get('extra_exit_reasons')}。"
                + (
                    " 假设「交易越频繁亏得越多」在本对比中成立。"
                    if (extra_ret.get("mean") or 0) < 0
                    else " 多出交易并非全部亏损，需结合窗口差异解读。"
                )
            ),
            "evidence": json.dumps(cmp_, ensure_ascii=False),
        }
    )
    return conclusions


def _recommendations(report: dict[str, Any]) -> list[dict[str, str]]:
    reg = report["regime_analysis"]
    cmp_ = report["run_compare"]
    recs = [
        {
            "item": "矩阵增加 first_day_filter / 入场日涨幅上限",
            "impact": "降低入场后首日即止损比例",
            "verify": "对比 stop_loss hold_days≤1 占比与 expectancy",
        },
        {
            "item": "矩阵对比 market_filter=none vs ma20（同 90 天窗口）",
            "impact": "量化 regime filter 对交易次数与止损分布的净效应",
            "verify": "跑 90 天 none 基准，复算 M2.4",
        },
        {
            "item": "收紧 max_entries_per_day 或提高 composite 阈值",
            "impact": "减少低质量边际交易（验证多出交易假设）",
            "verify": f"extra_trades 均值 {cmp_.get('extra_trades_ret', {}).get('mean')}% → 0",
        },
    ]
    if report["stop_industry"] and report["stop_industry"][0].get("pct", 0) >= 20:
        recs.append(
            {
                "item": f"行业暴露上限（{report['stop_industry'][0]['industry']} 等）",
                "impact": "降低单一行业下跌簇止损",
                "verify": "止损行业 HHI 下降",
            }
        )
    return recs


async def run_analysis(run_id: str, baseline_id: str, *, with_composite: bool = True) -> dict[str, Any]:
    target_meta = await _load_run_meta(run_id)
    baseline_meta = await _load_run_meta(baseline_id)
    target_daily = await _load_daily_trades(run_id)
    baseline_daily = await _load_daily_trades(baseline_id)

    target_closed_raw = _extract_closed_trades(target_daily)
    baseline_closed_raw = _extract_closed_trades(baseline_daily)

    start = date.fromisoformat(str(target_meta["params"].get("start")))
    end = date.fromisoformat(str(target_meta["params"].get("end")))
    top_k = int(target_meta["params"].get("top_k") or 4)

    symbols: set[str] = set()
    dates: set[date] = set()
    for tr in target_closed_raw + baseline_closed_raw:
        symbols.add(tr["symbol"])
        ed = date.fromisoformat(str(tr["entry_date"]))
        dates.add(ed)
        prev = ed - timedelta(days=10)
        for d in (prev, ed):
            dates.add(d)
        dates.add(date.fromisoformat(str(tr["exit_date"])))

    stock_data = await _load_stock_closes(symbols, dates)
    index_closes = await _load_index_closes(start, end)

    target_trades = enrich_trades(
        target_closed_raw,
        daily=target_daily,
        stock_data=stock_data,
        index_closes=index_closes,
        top_k=top_k,
        with_composite=with_composite,
    )
    baseline_trades = enrich_trades(
        baseline_closed_raw,
        daily=baseline_daily,
        stock_data=stock_data,
        index_closes=index_closes,
        top_k=int(baseline_meta["params"].get("top_k") or 4),
        with_composite=with_composite,
    )

    entry_quality = {
        "all": {
            "entry_day_move": _stats([t["entry_day_move_pct"] for t in target_trades if t.get("entry_day_move_pct") is not None]),
            "first_day_ret": _stats([t["first_day_ret_pct"] for t in target_trades if t.get("first_day_ret_pct") is not None]),
        },
        "stop_loss": _group_compare(target_trades, "stop_loss"),
        "take_profit": _group_compare(target_trades, "take_profit"),
    }

    report: dict[str, Any] = {
        "run_id": run_id,
        "baseline_run_id": baseline_id,
        "target_run": target_meta,
        "baseline_run": baseline_meta,
        "baseline_note": {
            "window": f"{baseline_meta['params'].get('start')} → {baseline_meta['params'].get('end')}",
            "excess": (baseline_meta.get("summary") or {}).get("excess_cumulative"),
        },
        "trades": target_trades,
        "entry_quality": entry_quality,
        "regime_analysis": _regime_stop_analysis(target_trades),
        "stop_industry": _industry_concentration(target_trades, "stop_loss"),
        "factor_stop": _factor_attribution(target_trades, "stop_loss"),
        "factor_win": _factor_attribution(target_trades, "take_profit"),
        "run_compare": _compare_runs_extra(target_trades, baseline_trades),
    }
    report["conclusions"] = _build_conclusions(report)
    report["recommendations"] = _recommendations(report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Signal replay trade post-mortem")
    parser.add_argument("--run-id", default=RUN_ID_TARGET)
    parser.add_argument("--baseline-run-id", default=RUN_ID_BASELINE)
    parser.add_argument("--output", default=str(ROOT / "docs" / "reports" / "trade_postmortem.md"))
    parser.add_argument("--json-output", default=str(ROOT / "docs" / "reports" / "trade_postmortem.json"))
    parser.add_argument("--skip-composite", action="store_true", help="Skip rank_by_composite (faster)")
    args = parser.parse_args()

    report = asyncio.run(
        run_analysis(args.run_id, args.baseline_run_id, with_composite=not args.skip_composite)
    )
    out_md = Path(args.output)
    out_json = Path(args.json_output)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(render_markdown(report), encoding="utf-8")
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"Wrote {out_md}")
    print(f"Wrote {out_json}")
    print("Regime stop_loss:", report["regime_analysis"]["stop_loss_by_regime"])
    print("Extra trades mean ret:", report["run_compare"]["extra_trades_ret"].get("mean"))


if __name__ == "__main__":
    main()
