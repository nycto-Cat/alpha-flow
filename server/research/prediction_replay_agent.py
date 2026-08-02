"""Agent-judgment layer for walk-forward prediction replay (A/B vs pure factors)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from server.research.composite import TOP_LONG, _to_a_code, next_trading_day, spearman_ic
from server.research.prediction_replay import (
    APRIORI_SELECTION_BIAS_NOTE,
    DEFAULT_FACTOR_LIMIT,
    DEFAULT_REWEIGHT_EVERY,
    IC_WINDOW_DAYS,
    LookaheadBiasError,
    filter_factors_for_day,
    load_eval_asof_index,
    load_factor_pool,
    persist_replay_result,
    preload_close_panel,
    preload_factor_panels,
    prev_trading_day,
    resolve_replay_mode,
    reweight_factors,
    run_replay,
    score_universe_with_contribs,
    summarize_daily,
    trading_days_between,
)
from server.research.prediction_replay import (
    hs300_ret_pg,
    next_day_returns,
)

logger = logging.getLogger(__name__)

CARD_KIND_ORDER = ("announce", "sentiment", "supply_chain", "other")
_BODY_TRUNC = 200


def _card_kind(meta: dict[str, Any], title: str) -> str:
    kind = str((meta or {}).get("kind") or "").strip().lower()
    if kind in CARD_KIND_ORDER:
        return kind
    t = (title or "").lower()
    if "公告" in t or "announce" in t:
        return "announce"
    if "舆情" in t or "sentiment" in t or "新闻" in t:
        return "sentiment"
    if "供应链" in t or "supply" in t:
        return "supply_chain"
    return "other"


def _truncate(text: str, n: int = _BODY_TRUNC) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    return s[:n] + ("…" if len(s) > n else "")


def assert_agent_replay_window(*, start: date, end: date) -> dict[str, Any]:
    """Knowledge-cutoff guard (signal-replay parity)."""
    from server.trading.replay_llm import knowledge_contamination_risk, parse_knowledge_cutoff

    cutoff = parse_knowledge_cutoff()
    grace_end = cutoff + timedelta(days=730)
    meta: dict[str, Any] = {
        "llm_knowledge_cutoff": cutoff.isoformat(),
        "knowledge_contamination_risk": knowledge_contamination_risk(start),
    }
    if end > grace_end:
        raise ValueError(
            f"agent replay end={end.isoformat()} exceeds knowledge cutoff grace ({grace_end.isoformat()})"
        )
    return meta


def load_cards_asof(
    symbols: list[str],
    as_of: date,
    *,
    per_kind: int = 2,
) -> dict[str, list[dict[str, Any]]]:
    """Analysis cards with created_at <= as_of EOD (PIT)."""
    from server.storage.db_sync import sync_session
    from server.storage.models import AnalysisCard

    codes = [_to_a_code(s) for s in symbols if s]
    if not codes:
        return {}
    cutoff = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in codes}
    with sync_session() as db:
        rows = (
            db.execute(
                select(AnalysisCard)
                .where(
                    AnalysisCard.symbol.in_(codes),
                    AnalysisCard.created_at <= cutoff,
                )
                .order_by(AnalysisCard.created_at.desc())
            )
        ).scalars().all()
    by_sym_kind: dict[str, dict[str, list[Any]]] = {c: {k: [] for k in CARD_KIND_ORDER} for c in codes}
    for row in rows:
        sym = _to_a_code(str(row.symbol or ""))
        if sym not in by_sym_kind:
            continue
        kind = _card_kind(dict(row.meta or {}), row.title or "")
        bucket = by_sym_kind[sym][kind]
        if len(bucket) >= per_kind:
            continue
        body = ""
        for ev in row.evidence or []:
            if isinstance(ev, str):
                body += ev + " "
            elif isinstance(ev, dict):
                body += str(ev.get("text") or ev.get("body") or "") + " "
        bucket.append(
            {
                "kind": kind,
                "title": (row.title or "")[:120],
                "view": row.view,
                "body": _truncate(body or row.title or ""),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    for sym in codes:
        flat: list[dict[str, Any]] = []
        for kind in CARD_KIND_ORDER:
            flat.extend(by_sym_kind[sym][kind])
        out[sym] = flat
    return out


def load_capital_flow_sum(symbol: str, as_of: date, *, days: int = 5) -> float | None:
    """Sum main_net_inflow over last N trading days with trade_date <= as_of."""
    from server.storage.db_sync import sync_session
    from server.storage.models import CapitalFlow

    code = _to_a_code(symbol)
    with sync_session() as db:
        rows = (
            db.execute(
                select(CapitalFlow)
                .where(
                    CapitalFlow.scope == "stock",
                    CapitalFlow.scope_key == code,
                    CapitalFlow.trade_date <= as_of,
                )
                .order_by(CapitalFlow.trade_date.desc())
                .limit(days)
            )
        ).scalars().all()
    if not rows:
        return None
    total = 0.0
    n = 0
    for r in rows:
        v = r.main_net_inflow if r.main_net_inflow is not None else r.net_inflow
        if v is None:
            continue
        total += float(v)
        n += 1
    return round(total, 2) if n else None


def market_layer_asof(
    *,
    as_of: date,
    prev_td: date | None,
    closes: dict[str, dict[str, float]],
) -> dict[str, Any]:
    """Regime (index vs MA20 on t-1) + market breadth on t."""
    from server.storage.db_sync import sync_session
    from server.storage.models import StockDaily

    regime = "unknown"
    with sync_session() as db:
        idx_rows = (
            db.execute(
                select(StockDaily.trade_date, StockDaily.close)
                .where(
                    StockDaily.symbol.in_(("000300", "SH000300", "399300")),
                    StockDaily.trade_date <= (prev_td or as_of),
                    StockDaily.close.is_not(None),
                )
                .order_by(StockDaily.trade_date.desc())
                .limit(25)
            )
        ).all()
    if len(idx_rows) >= 20:
        prices = [float(r[1]) for r in reversed(idx_rows[:20])]
        ma20 = sum(prices) / len(prices)
        last = prices[-1]
        regime = "bull" if last >= ma20 else "bear"

    day_closes = closes.get(as_of.isoformat()) or {}
    prev_closes = closes.get((prev_td or as_of).isoformat()) or {}
    up = 0
    total = 0
    for sym, c1 in day_closes.items():
        c0 = prev_closes.get(sym)
        if c0 and c1 and c0 > 0:
            total += 1
            if c1 >= c0:
                up += 1
    breadth = round(up / total, 4) if total else None
    return {
        "regime": regime,
        "breadth_up_ratio": breadth,
        "as_of": as_of.isoformat(),
        "prev_td": prev_td.isoformat() if prev_td else None,
    }


def build_candidate_pool(
    scored: dict[str, dict[str, Any]],
    *,
    top_n: int,
) -> tuple[list[str], list[str], list[str]]:
    """Long/short candidate unions (2×top_n each side)."""
    ranked = sorted(scored.items(), key=lambda x: float(x[1]["score"]), reverse=True)
    long_cands = [s for s, _ in ranked[: max(top_n * 2, top_n)]]
    short_cands = [s for s, _ in ranked[-max(top_n * 2, top_n) :]]
    all_cands = list(dict.fromkeys(long_cands + short_cands))
    return long_cands, short_cands, all_cands


def build_evidence_pack(
    *,
    trade_date: date,
    market: dict[str, Any],
    candidates: list[str],
    scored: dict[str, dict[str, Any]],
    cards: dict[str, list[dict[str, Any]]],
    flow_sums: dict[str, float | None],
) -> tuple[dict[str, Any], float]:
    """Compact evidence for LLM; returns pack + context_coverage."""
    packs: list[dict[str, Any]] = []
    with_cards = 0
    for sym in candidates:
        sc = scored.get(sym) or {}
        contribs = sc.get("contribs") or []
        top3 = ", ".join(f"{c['name']}({c['contribution']})" for c in contribs[:3])
        card_lines = cards.get(sym) or []
        if card_lines:
            with_cards += 1
        cf = flow_sums.get(sym)
        packs.append(
            {
                "symbol": sym,
                "score": round(float(sc.get("score") or 0), 4),
                "top_factors": top3 or "—",
                "cards": card_lines,
                "capital_flow_5d": cf,
            }
        )
    coverage = with_cards / len(candidates) if candidates else 0.0
    pack = {
        "trade_date": trade_date.isoformat(),
        "market": market,
        "candidates": packs,
        "instruction": "只允许使用给定证据，禁止引入证据外的任何事实",
    }
    return pack, round(coverage, 4)


def parse_agent_selection(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    if not isinstance(raw, dict):
        return None, False
    longs = raw.get("long") or raw.get("longs") or []
    shorts = raw.get("short") or raw.get("shorts") or []
    rationale = raw.get("rationale") or {}
    if not isinstance(longs, list) or not isinstance(shorts, list):
        return None, False
    out_long: list[str] = []
    out_short: list[str] = []
    for item in longs:
        if isinstance(item, str):
            out_long.append(_to_a_code(item))
        elif isinstance(item, dict) and item.get("symbol"):
            out_long.append(_to_a_code(str(item["symbol"])))
    for item in shorts:
        if isinstance(item, str):
            out_short.append(_to_a_code(item))
        elif isinstance(item, dict) and item.get("symbol"):
            out_short.append(_to_a_code(str(item["symbol"])))
    if not isinstance(rationale, dict):
        rationale = {}
    return {"long": out_long, "short": out_short, "rationale": rationale}, True


def _extract_json_object(text: str) -> dict[str, Any] | None:
    from server.trading.llm_decision_parse import parse_llm_decision

    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    parsed, _ = parse_llm_decision({"actions": []})
    del parsed
    return None


async def agent_llm_select(
    evidence: dict[str, Any],
    *,
    top_n: int,
    llm_model: str | None = None,
) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    from server.config import get_settings
    from server.core.model_provider import ModelProvider

    settings = get_settings()
    model = llm_model or settings.llm_model
    prompt = (
        "你是 A 股量化研究助手。根据下列 walk-forward 证据（截至当日收盘），"
        f"从候选池中选出最多 {top_n} 只多头与 {top_n} 只空头（可少于 top_n，允许弃权）。"
        "输出 JSON："
        '{"long":["600519",...],"short":["600000",...],'
        '"rationale":{"600519":"理由..."}}'
        "\n\n证据包：\n"
        + json.dumps(evidence, ensure_ascii=False)
    )
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    meta: dict[str, Any] = {"llm_model": model, "prompt_hash": prompt_hash}
    provider = ModelProvider(settings)
    try:
        data = await provider.complete_json(
            messages=[
                {"role": "system", "content": "只输出 JSON，不要 markdown。"},
                {"role": "user", "content": prompt},
            ],
            model=model,
        )
        raw = json.dumps(data, ensure_ascii=False)
        parsed, ok = parse_agent_selection(data)
        meta["parse_ok"] = ok
        return parsed, raw, meta
    except Exception as exc:  # noqa: BLE001
        logger.warning("agent replay LLM fail: %s", exc)
        meta["parse_ok"] = False
        meta["error"] = str(exc)
        return None, str(exc), meta


def _run_async(coro: Any) -> Any:
    return asyncio.run(coro)


def persist_agent_decision_row(
    *,
    run_id: str,
    trade_date: str,
    prompt_hash: str,
    raw_response: str,
    parsed: dict[str, Any],
    fallback: bool,
    context_coverage: float | None,
    meta: dict[str, Any] | None = None,
) -> None:
    from server.storage.db_sync import sync_session
    from server.storage.models import ReplayAgentDecision

    with sync_session() as db:
        db.add(
            ReplayAgentDecision(
                id=uuid4().hex,
                run_id=run_id,
                trade_date=trade_date,
                prompt_hash=prompt_hash,
                raw_response=raw_response[:50000],
                parsed=dict(parsed or {}),
                fallback=fallback,
                context_coverage=context_coverage,
                meta=dict(meta or {}),
            )
        )
        db.commit()


async def list_agent_decisions(run_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
    from server.storage.db import get_session_factory
    from server.storage.models import ReplayAgentDecision

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(ReplayAgentDecision)
                .where(ReplayAgentDecision.run_id == run_id)
                .order_by(ReplayAgentDecision.trade_date.asc())
                .limit(min(max(limit, 1), 500))
            )
        ).scalars().all()
    return [
        {
            "id": r.id,
            "run_id": r.run_id,
            "trade_date": r.trade_date,
            "prompt_hash": r.prompt_hash,
            "raw_response": r.raw_response,
            "parsed": r.parsed or {},
            "fallback": r.fallback,
            "context_coverage": r.context_coverage,
            "meta": r.meta or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def run_agent_replay(
    *,
    start: date,
    end: date,
    reweight_every: int = DEFAULT_REWEIGHT_EVERY,
    top_n: int = TOP_LONG,
    universe: str = "CSI300",
    ab_label: str | None = "agent",
    ab_group_id: str | None = None,
    persist: bool = True,
    factor_limit: int = DEFAULT_FACTOR_LIMIT,
    ignore_created_at: bool = False,
    replay_mode: str | None = None,
    llm_model: str | None = None,
    dry_run_llm: bool = False,
) -> dict[str, Any]:
    """Walk-forward replay with daily LLM long/short selection from factor candidates."""
    if end < start:
        raise ValueError("end < start")

    mode = resolve_replay_mode(replay_mode=replay_mode, ignore_created_at=ignore_created_at)
    window_meta = assert_agent_replay_window(start=start, end=end)

    cal_start = start - timedelta(days=IC_WINDOW_DAYS * 2 + 40)
    calendar = trading_days_between(cal_start, end + timedelta(days=15))
    trade_days = [d for d in calendar if start <= d <= end]
    if not trade_days:
        raise RuntimeError(f"no trading days in [{start}, {end}]")

    all_factors = load_factor_pool(
        end,
        limit=factor_limit,
        replay_mode=mode,
    )
    if not all_factors:
        raise RuntimeError("no factors in pool for replay range")

    eval_index = load_eval_asof_index([str(f["id"]) for f in all_factors])

    panels, panel_meta = preload_factor_panels(all_factors, start=start, end=end, universe=universe)
    closes = preload_close_panel(start=start, end=end, universe=universe)

    factor_ids = [str(f["id"]) for f in all_factors]
    with_panel_ids = [fid for fid, p in panels.items() if p]
    frozen_weights: dict[str, float] = {}
    frozen_flips: dict[str, bool] = {}
    frozen_kept: list[str] = []
    days_since_reweight = reweight_every

    daily_rows: list[dict[str, Any]] = []
    pending_decisions: list[dict[str, Any]] = []
    fallback_days = 0
    coverage_vals: list[float] = []
    factors_available_series: list[dict[str, Any]] = []
    run_id = uuid4().hex

    for t in trade_days:
        prev_td = prev_trading_day(calendar, t)
        if prev_td is None:
            continue

        factors_t = filter_factors_for_day(
            all_factors,
            t=t,
            prev_td=prev_td,
            replay_mode=mode,
            eval_index=eval_index,
        )
        factors_available_series.append(
            {"trade_date": t.isoformat(), "n": len(factors_t)}
        )
        if not factors_t:
            continue

        need_reweight = days_since_reweight >= reweight_every or not frozen_weights
        reweight_meta: dict[str, Any] = {"reweighted": False}
        if need_reweight:
            try:
                w, ics, flips, kept, win_end = reweight_factors(
                    as_of=t,
                    prev_td=prev_td,
                    calendar=calendar,
                    factor_meta=factors_t,
                    panels=panels,
                    closes=closes,
                    window=IC_WINDOW_DAYS,
                )
            except LookaheadBiasError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("agent reweight fail %s: %s", t, exc)
                w, flips, kept, win_end = {}, {}, [], prev_td
            if w:
                frozen_weights, frozen_flips, frozen_kept = w, flips, kept
                days_since_reweight = 0
                reweight_meta = {
                    "reweighted": True,
                    "window_end": win_end.isoformat(),
                    "n_factors": len(kept),
                }
        else:
            frozen_kept = [fid for fid in frozen_kept if any(f["id"] == fid for f in factors_t)]
            frozen_weights = {k: v for k, v in frozen_weights.items() if k in frozen_kept}

        days_since_reweight += 1
        if not frozen_weights:
            continue

        scored = score_universe_with_contribs(
            as_of=t,
            factor_meta=factors_t,
            panels=panels,
            weights=frozen_weights,
            flips=frozen_flips,
            kept=frozen_kept,
        )
        scores = {sym: float(v["score"]) for sym, v in scored.items()}
        if len(scores) < top_n:
            continue

        _, _, candidates = build_candidate_pool(scored, top_n=top_n)
        cards = load_cards_asof(candidates, t)
        flow_sums = {sym: load_capital_flow_sum(sym, t) for sym in candidates}
        market = market_layer_asof(as_of=t, prev_td=prev_td, closes=closes)
        evidence, coverage = build_evidence_pack(
            trade_date=t,
            market=market,
            candidates=candidates,
            scored=scored,
            cards=cards,
            flow_sums=flow_sums,
        )
        coverage_vals.append(coverage)

        parsed: dict[str, Any] | None = None
        raw = ""
        llm_meta: dict[str, Any] = {}
        agent_fallback = False

        if dry_run_llm:
            ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
            parsed = {
                "long": [s for s, _ in ranked[:top_n]],
                "short": [s for s, _ in ranked[-top_n:]],
                "rationale": {},
            }
            raw = json.dumps({"dry_run": True, **parsed}, ensure_ascii=False)
            llm_meta = {"dry_run": True}
        else:
            parsed, raw, llm_meta = _run_async(
                agent_llm_select(evidence, top_n=top_n, llm_model=llm_model)
            )

        if not parsed:
            agent_fallback = True
            fallback_days += 1
            daily_rows.append(
                {
                    "trade_date": t.isoformat(),
                    "ic": None,
                    "top20_ret": None,
                    "bench_ret": None,
                    "hit": None,
                    "meta": {
                        **reweight_meta,
                        "agent_fallback": True,
                        "context_coverage": coverage,
                    },
                }
            )
            pending_decisions.append(
                {
                    "trade_date": t.isoformat(),
                    "prompt_hash": str(llm_meta.get("prompt_hash") or ""),
                    "raw_response": raw,
                    "parsed": {},
                    "fallback": True,
                    "context_coverage": coverage,
                    "meta": llm_meta,
                }
            )
            continue

        long_pick = [s for s in parsed.get("long") or [] if s in scores][:top_n]
        short_pick = [s for s in parsed.get("short") or [] if s in scores][:top_n]

        t1 = next_trading_day(t)
        rets = next_day_returns(closes, t, t1)
        sc_list: list[float] = []
        rt_list: list[float] = []
        for sym, sc in scores.items():
            if sym in rets:
                sc_list.append(sc)
                rt_list.append(rets[sym])
        ic = spearman_ic(sc_list, rt_list)

        top_rets = [rets[s] for s in long_pick if s in rets]
        top20_ret = (sum(top_rets) / len(top_rets)) if top_rets else None
        hit = sum(1 for r in top_rets if r > 0) / len(top_rets) if top_rets else None
        bench = hs300_ret_pg(t, t1)

        daily_rows.append(
            {
                "trade_date": t.isoformat(),
                "ic": round(ic, 6) if ic is not None else None,
                "top20_ret": round(top20_ret, 6) if top20_ret is not None else None,
                "bench_ret": round(bench, 6) if bench is not None else None,
                "hit": round(hit, 4) if hit is not None else None,
                "meta": {
                    **reweight_meta,
                    "target_date": t1.isoformat(),
                    "agent_fallback": False,
                    "context_coverage": coverage,
                    "agent_long": long_pick,
                    "agent_short": short_pick,
                    "agent_rationale": parsed.get("rationale") or {},
                    "factors_available_n": len(factors_t),
                },
            }
        )
        pending_decisions.append(
            {
                "trade_date": t.isoformat(),
                "prompt_hash": str(llm_meta.get("prompt_hash") or ""),
                "raw_response": raw,
                "parsed": parsed,
                "fallback": False,
                "context_coverage": coverage,
                "meta": llm_meta,
            }
        )

    summary = summarize_daily(daily_rows, exclude_agent_fallback=True)
    summary["fallback_days"] = fallback_days
    summary["context_coverage_mean"] = (
        round(sum(coverage_vals) / len(coverage_vals), 4) if coverage_vals else None
    )

    params = {
        "reweight_every": reweight_every,
        "top_n": top_n,
        "universe": universe,
        "mode": "agent",
        "factor_limit": factor_limit,
        "replay_mode": mode,
        "ignore_created_at": mode == "research",
        "factor_ids": factor_ids,
        "factor_ids_with_panel": with_panel_ids,
        "cf_estimate_share": panel_meta.get("cf_estimate_share"),
        "factors_available_n_series": factors_available_series,
        "factors_available_n_mean": round(
            sum(x["n"] for x in factors_available_series) / max(1, len(factors_available_series)),
            2,
        )
        if factors_available_series
        else 0,
        **window_meta,
    }
    if mode == "research":
        params["contamination_risk"] = True
    elif mode == "apriori":
        params["selection_bias_note"] = APRIORI_SELECTION_BIAS_NOTE

    result = {
        "id": run_id,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "params": params,
        "ab_label": ab_label,
        "ab_group_id": ab_group_id,
        "summary": summary,
        "status": "done",
        "daily": daily_rows,
        "n_daily": len(daily_rows),
        "contamination_risk": bool(
            mode == "research" or window_meta.get("knowledge_contamination_risk")
        ),
        "replay_mode": mode,
        "selection_bias_note": params.get("selection_bias_note"),
    }
    if persist:
        persist_replay_result(result)
        for row in pending_decisions:
            persist_agent_decision_row(run_id=run_id, **row)
    return result


def run_factor_agent_ab(
    *,
    start: date,
    end: date,
    reweight_every: int = DEFAULT_REWEIGHT_EVERY,
    **kwargs: Any,
) -> dict[str, Any]:
    """A=mechanical factor composite vs B=Agent LLM judgment."""
    agent_kw = dict(kwargs)
    dry_run_llm = bool(agent_kw.pop("dry_run_llm", False))
    llm_model = agent_kw.pop("llm_model", None)
    group = uuid4().hex
    factor = run_replay(
        start=start,
        end=end,
        reweight_every=reweight_every,
        ab_label="factor_only",
        ab_group_id=group,
        **agent_kw,
    )
    agent = run_agent_replay(
        start=start,
        end=end,
        reweight_every=reweight_every,
        ab_label="agent",
        ab_group_id=group,
        dry_run_llm=dry_run_llm,
        llm_model=llm_model,
        **agent_kw,
    )
    sf = factor.get("summary") or {}
    sa = agent.get("summary") or {}

    def _delta(a: Any, b: Any) -> float | None:
        if a is None or b is None:
            return None
        return round(float(b) - float(a), 6)

    compare = {
        "ab_group_id": group,
        "ab_mode": "agent",
        "factor_only_run_id": factor["id"],
        "agent_run_id": agent["id"],
        "mean_ic_factor": sf.get("mean_ic"),
        "mean_ic_agent": sa.get("mean_ic"),
        "mean_ic_delta": _delta(sf.get("mean_ic"), sa.get("mean_ic")),
        "icir_factor": sf.get("icir"),
        "icir_agent": sa.get("icir"),
        "icir_delta": _delta(sf.get("icir"), sa.get("icir")),
        "cum_excess_factor": sf.get("cum_excess"),
        "cum_excess_agent": sa.get("cum_excess"),
        "cum_excess_delta": _delta(sf.get("cum_excess"), sa.get("cum_excess")),
        "fallback_days": sa.get("fallback_days"),
        "context_coverage_mean": sa.get("context_coverage_mean"),
        "note": "正 delta 表示 Agent 判断优于纯因子",
    }
    return {"factor_only": factor, "agent": agent, "compare": compare}


def cards_visible_asof(cards: list[dict[str, Any]], as_of: date) -> list[dict[str, Any]]:
    """Filter card dicts for PIT (test helper)."""
    cutoff = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
    out: list[dict[str, Any]] = []
    for c in cards:
        raw = c.get("created_at")
        if not raw:
            continue
        try:
            ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if ts <= cutoff:
                out.append(c)
        except ValueError:
            continue
    return out
