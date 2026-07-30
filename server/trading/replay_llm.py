"""LLM decision layer for signal replay (as-of firewall, no consult)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.config import get_settings
from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import KnowledgeItem, SignalReplayDecision
from server.trading.auto_trade import llm_decide
from server.trading.guard import GuardContext, ProposedOrder, guard_order
from server.trading.llm_decision_parse import parse_llm_decision
from server.trading.signal_replay import SimPortfolio, _pool_items_ranked, _portfolio_equity, _sellable

logger = logging.getLogger(__name__)


def parse_knowledge_cutoff() -> date:
    raw = (get_settings().llm_knowledge_cutoff or "2025-06-30").strip()[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return date(2025, 6, 30)


def knowledge_contamination_risk(window_start: date) -> bool:
    """True when replay window may overlap model parametric memory."""
    return window_start < parse_knowledge_cutoff()


async def load_news_asof(
    symbols: list[str],
    as_of: date,
    *,
    per_symbol: int = 3,
) -> dict[str, list[dict[str, str]]]:
    """Knowledge items with data_asof date <= as_of (PIT firewall)."""
    codes = [normalize_symbol(s) for s in symbols if s]
    if not codes:
        return {}
    cutoff = datetime.combine(as_of, datetime.max.time()).replace(tzinfo=timezone.utc)
    out: dict[str, list[dict[str, str]]] = {c: [] for c in codes}
    factory = get_session_factory()
    async with factory() as db:
        for code in codes:
            rows = (
                await db.execute(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.status == "active",
                        KnowledgeItem.symbols.contains([code]),
                        KnowledgeItem.data_asof <= cutoff,
                    )
                    .order_by(KnowledgeItem.data_asof.desc())
                    .limit(per_symbol)
                )
            ).scalars().all()
            for r in rows:
                out[code].append(
                    {
                        "title": (r.title or "")[:120],
                        "snippet": (r.body or "")[:200].replace("\n", " "),
                        "publish_time": r.data_asof.isoformat() if r.data_asof else "",
                    }
                )
    return out


def collect_context_timestamps(bundle: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract (field_path, iso_timestamp) pairs from LLM context for firewall audit."""
    found: list[tuple[str, str]] = []

    def _add(path: str, val: Any) -> None:
        if val is None:
            return
        if isinstance(val, datetime):
            found.append((path, val.isoformat()))
        elif isinstance(val, date):
            found.append((path, val.isoformat()))
        elif isinstance(val, str) and len(val) >= 10 and val[4] == "-":
            found.append((path, val[:10]))

    _add("trade_date", bundle.get("trade_date"))
    comp = ((bundle.get("rank_by_composite") or {}).get("data") or {})
    _add("composite.as_of", comp.get("as_of") or comp.get("score_day"))
    flow = ((bundle.get("capital_flow_rank") or {}).get("data") or {})
    _add("flow.end", flow.get("end") or flow.get("trade_date"))
    for sym, items in (bundle.get("news_asof") or {}).items():
        for i, it in enumerate(items):
            _add(f"news.{sym}[{i}]", it.get("publish_time"))
    return found


def assert_context_firewall(bundle: dict[str, Any], as_of: date) -> None:
    """Raise ValueError if any context timestamp is after as_of."""
    as_of_s = as_of.isoformat()
    for path, ts in collect_context_timestamps(bundle):
        if not ts:
            continue
        day = ts[:10]
        if day > as_of_s:
            raise ValueError(f"lookahead context {path}={ts} > as_of={as_of_s}")


def _sim_positions_for_llm(
    portfolio: SimPortfolio,
    prices: dict[str, float],
    trade_date: date,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sym, pos in portfolio.positions.items():
        if pos.quantity <= 0:
            continue
        last = prices.get(sym) or pos.cost
        out.append(
            {
                "symbol": sym,
                "quantity": pos.quantity,
                "cost": round(pos.cost, 4),
                "last": last,
                "sellable": _sellable(pos, trade_date),
            }
        )
    return out


def _build_quotes_pit(symbols: set[str], prices: dict[str, float]) -> dict[str, dict[str, Any]]:
    """Replay quotes from same-day close only (no StockSnapshot)."""
    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        px = prices.get(sym)
        if px is None or px <= 0:
            continue
        out[sym] = {
            "name": "",
            "last": float(px),
            "prev_close": None,
            "change_pct": None,
            "volume": None,
            "suspended": False,
        }
    return out


async def build_replay_llm_bundle(
    *,
    trade_date: date,
    portfolio: SimPortfolio,
    prices: dict[str, float],
    market_bundle: dict[str, Any],
    candidate_pool: dict[str, Any],
    initial_cash: float,
    day_index: int,
    total_days: int,
    last_decision_summary: str | None,
) -> dict[str, Any]:
    equity = _portfolio_equity(portfolio, prices, {})
    positions = _sim_positions_for_llm(portfolio, prices, trade_date)
    syms = {normalize_symbol(p["symbol"]) for p in positions}
    syms.update(candidate_pool.get("symbols") or [])
    news = await load_news_asof(sorted(syms), trade_date)

    cum_pnl = equity - float(initial_cash)
    cum_ret = cum_pnl / initial_cash if initial_cash > 0 else 0.0
    bundle: dict[str, Any] = {
        "trade_date": trade_date.isoformat(),
        "account": {
            "cash": round(portfolio.cash, 4),
            "total_assets": round(equity, 4),
            "cumulative_pnl": round(cum_pnl, 4),
            "cumulative_return": round(cum_ret, 6),
            "initial_cash": initial_cash,
        },
        "positions": positions,
        "rank_by_composite": market_bundle.get("rank_by_composite"),
        "capital_flow_rank": market_bundle.get("capital_flow_rank"),
        "flow_divergence": market_bundle.get("flow_divergence"),
        "news_asof": news,
        "expert_consult": {"disabled": True, "note": "回放 LLM 模式未接入会诊（独立任务）"},
        "last_decision": (
            {"trade_date": trade_date.isoformat(), "summary": last_decision_summary}
            if last_decision_summary
            else None
        ),
    }
    assert_context_firewall(bundle, trade_date)
    return bundle


def replay_progress_snapshot(
    *,
    equity: float,
    initial_cash: float,
    day_index: int,
    total_days: int,
) -> dict[str, Any]:
    ret_pct = (equity / initial_cash - 1.0) * 100.0 if initial_cash > 0 else 0.0
    return {
        "current_return_pct": round(ret_pct, 2),
        "target_return_pct": 20.0,
        "time_progress": round(day_index / max(1, total_days), 4),
        "days_remaining": max(0, total_days - day_index),
        "daily_return_needed_pct": 0.0,
    }


async def replay_llm_decide_day(
    bundle: dict[str, Any],
    progress: dict[str, Any],
    candidate_pool: dict[str, Any],
    *,
    llm_model: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Call LLM with timeout; never fall back to mechanical targets."""
    settings = get_settings()
    timeout_s = max(10, int(settings.replay_llm_timeout_s))
    t0 = time.perf_counter()
    meta: dict[str, Any] = {"llm_model": llm_model or settings.llm_model, "timeout_s": timeout_s}

    input_summary = json.dumps(
        {
            "trade_date": bundle.get("trade_date"),
            "pool_n": candidate_pool.get("count"),
            "positions_n": len(bundle.get("positions") or []),
            "news_symbols": len(bundle.get("news_asof") or {}),
        },
        ensure_ascii=False,
    )

    try:
        decision = await asyncio.wait_for(
            llm_decide(bundle, progress, candidate_pool, llm_model=llm_model),
            timeout=timeout_s,
        )
        meta["ok"] = True
    except asyncio.TimeoutError:
        decision = {
            "summary": "LLM 超时",
            "actions": [
                {
                    "symbol": "",
                    "side": "hold",
                    "quantity_pct": 0,
                    "rationale": f"模型调用超时（>{timeout_s}s），当日不新开仓，持有不动",
                }
            ],
        }
        meta["ok"] = False
        meta["error"] = "timeout"
    except Exception as exc:  # noqa: BLE001
        logger.warning("replay LLM failed: %s", exc)
        decision = {
            "summary": "LLM 失败",
            "actions": [
                {
                    "symbol": "",
                    "side": "hold",
                    "quantity_pct": 0,
                    "rationale": f"模型调用失败，当日不新开仓：{exc}",
                }
            ],
        }
        meta["ok"] = False
        meta["error"] = str(exc)

    meta["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    meta["input_summary"] = input_summary
    meta["output_raw_before_parse"] = json.dumps(decision, ensure_ascii=False)

    decision, parse_meta = parse_llm_decision(decision if isinstance(decision, dict) else None)
    meta.update(parse_meta)
    if parse_meta.get("parse_error"):
        meta["ok"] = False
        meta.setdefault("error", "parse_error")
        logger.warning(
            "replay LLM parse_error trade_date=%s warnings=%s",
            bundle.get("trade_date"),
            parse_meta.get("parse_warnings"),
        )

    meta["output_raw"] = json.dumps(decision, ensure_ascii=False)
    rationales = [
        str(a.get("rationale") or "")
        for a in (decision.get("actions") or [])
        if isinstance(a, dict)
    ]
    meta["rationale"] = "\n---\n".join(r for r in rationales if r)[:8000]
    return decision, meta


def llm_decision_to_targets(
    decision: dict[str, Any],
    *,
    candidate_pool: dict[str, Any],
    portfolio: SimPortfolio,
    prices: dict[str, float],
    trade_date: date,
    top_k: int,
    max_position_pct: float,
    mechanical_targets: list[str],
    llm_failed: bool,
    parse_failed: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    """Map LLM actions → rebalance target list; on failure hold-only."""
    stats: dict[str, Any] = {
        "guard_blocked": 0,
        "pool_rejected": 0,
        "llm_buys": 0,
        "llm_sells": 0,
        "llm_holds": 0,
        "consult_veto": 0,
        "llm_rejected_items": [],
        "out_of_pool_items": [],
        "llm_chosen_symbols": [],
        "llm_buy_actions": [],
        "parse_failed": parse_failed,
    }
    held = {s for s, p in portfolio.positions.items() if p.quantity > 0}
    pool_set = set(candidate_pool.get("symbols") or [])

    if llm_failed or parse_failed:
        ranked_held = [s for s in _pool_items_ranked(candidate_pool) if s in held]
        extras = [s for s in sorted(held) if s not in ranked_held]
        return (ranked_held + extras)[: max(1, top_k)], {**stats, "llm_failure": llm_failed, "parse_failed": parse_failed}

    equity = _portfolio_equity(portfolio, prices, {})
    positions_map = {
        normalize_symbol(p["symbol"]): p for p in _sim_positions_for_llm(portfolio, prices, trade_date)
    }
    quotes = _build_quotes_pit(set(positions_map) | pool_set, prices)
    ctx = GuardContext(
        cash=float(portfolio.cash),
        total_assets=max(equity, 1.0),
        max_positions=top_k,
        max_position_pct=max_position_pct,
        max_daily_orders=0,
        today_order_count=0,
        positions=positions_map,
        quotes=quotes,
        candidate_pool=pool_set,
    )

    targets: set[str] = set(held)
    for action in decision.get("actions") or []:
        if not isinstance(action, dict):
            continue
        side = str(action.get("side") or "hold").lower()
        sym = normalize_symbol(str(action.get("symbol") or ""))
        rationale = str(action.get("rationale") or "").strip()
        pool_override = bool(action.get("pool_override"))

        if side in {"hold", "reject"}:
            stats["llm_holds"] += 1
            if side == "reject" and sym:
                stats["llm_rejected_items"].append(
                    {"symbol": sym, "rationale": rationale or str(decision.get("summary") or "")[:200]}
                )
            continue
        if not sym:
            continue

        if side == "buy":
            in_pool = sym in pool_set
            if not in_pool:
                stats["out_of_pool_items"].append(
                    {"symbol": sym, "detail": "LLM 买入标的不在候选池"}
                )
                stats["guard_blocked"] += 1
                continue
            targets.add(sym)
            stats["llm_buys"] += 1
            stats["llm_chosen_symbols"].append(sym)
            stats["llm_buy_actions"].append(
                {
                    "symbol": sym,
                    "rationale": rationale[:500],
                    "quantity_pct": action.get("quantity_pct"),
                }
            )
            continue

        if side == "sell" and sym in held:
            order = ProposedOrder(
                symbol=sym,
                side=side,
                quantity=float(positions_map.get(sym, {}).get("sellable") or 0),
                rationale=rationale,
                price=prices.get(sym),
            )
            verdict = guard_order(order, ctx)
            if not verdict.ok:
                stats["guard_blocked"] += 1
                continue
            targets.discard(sym)
            stats["llm_sells"] += 1

    ranked = _pool_items_ranked(candidate_pool)
    ordered = [s for s in ranked if s in targets]
    for s in sorted(targets):
        if s not in ordered:
            ordered.append(s)
    return ordered[: max(1, int(top_k))], stats


async def persist_replay_decision(
    run_id: str,
    trade_date: date,
    meta: dict[str, Any],
) -> None:
    if not run_id:
        return
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            SignalReplayDecision(
                id=uuid4().hex,
                run_id=run_id,
                trade_date=trade_date,
                input_summary=str(meta.get("input_summary") or "")[:16000],
                output_raw=str(meta.get("output_raw") or "")[:64000],
                rationale=(meta.get("rationale") or None),
                tokens=meta.get("tokens"),
                latency_ms=meta.get("latency_ms"),
                meta={k: v for k, v in meta.items() if k not in {"input_summary", "output_raw", "output_raw_before_parse", "rationale"}},
            )
        )
        await db.commit()


async def list_replay_decisions(run_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(SignalReplayDecision)
                .where(SignalReplayDecision.run_id == run_id)
                .order_by(SignalReplayDecision.trade_date.desc())
                .limit(limit)
            )
        ).scalars().all()
    return [
        {
            "id": r.id,
            "trade_date": r.trade_date.isoformat(),
            "input_summary": r.input_summary,
            "output_raw": r.output_raw,
            "rationale": r.rationale,
            "tokens": r.tokens,
            "latency_ms": r.latency_ms,
            "meta": r.meta,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def compare_runs_summary(run_a: dict[str, Any], run_b: dict[str, Any]) -> dict[str, Any]:
    sa = run_a.get("summary") or {}
    sb = run_b.get("summary") or {}
    pa = run_a.get("params") or {}
    pb = run_b.get("params") or {}
    excess_a = float(sa.get("excess_cumulative") or 0)
    excess_b = float(sb.get("excess_cumulative") or 0)
    llm_stats = sa.get("llm_stats") or sb.get("llm_stats") or {}
    return {
        "run_a_id": run_a.get("id"),
        "run_b_id": run_b.get("id"),
        "run_a_mode": pa.get("decision_mode") or "mechanical",
        "run_b_mode": pb.get("decision_mode") or "mechanical",
        "mechanical_excess": excess_a if (pa.get("decision_mode") or "mechanical") == "mechanical" else excess_b,
        "llm_excess": excess_b if pb.get("decision_mode") == "llm" else excess_a,
        "llm_alpha": excess_b - excess_a if pb.get("decision_mode") == "llm" else excess_a - excess_b,
        "summary_a": sa,
        "summary_b": sb,
        "llm_stats": llm_stats,
        "contamination_risk_a": bool(pa.get("contamination_risk")),
        "contamination_risk_b": bool(pb.get("contamination_risk")),
    }
