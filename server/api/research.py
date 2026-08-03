"""Research verification REST API (M7 / plan §7)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.plugins.backtest_engine import run_factor_backtest
from server.research import backtests as bt_svc
from server.research import cases as case_svc
from server.research import factors as factor_svc
from server.research import freshness as fresh_svc
from server.research.composite import (
    format_prediction_table,
    persist_prediction_cards,
    preview_next_prediction_session,
    rank_by_composite,
)
from server.research.prediction_run import (
    PredictionRunConflict,
    prediction_run_guard,
    prediction_run_note,
    prediction_run_status,
)
from server.research.prediction_stats import latest_predictions, prediction_stats

router = APIRouter(prefix="/api", tags=["research"])


class CaseCreateBody(BaseModel):
    symbol: str
    stance: str = "关注"
    thesis: str = ""
    evidence_card_ids: list[str] = Field(default_factory=list)
    factor_ids: list[str] = Field(default_factory=list)
    backtest_id: str | None = None
    risks: list[str] = Field(default_factory=list)
    session_id: str | None = None
    created_by: str = "strategy_manager"
    meta: dict[str, Any] = Field(default_factory=dict)


class CasePatchBody(BaseModel):
    factor_ids: list[str] | None = None
    backtest_id: str | None = None
    risks: list[str] | None = None
    thesis: str | None = None
    stance: str | None = None
    operator: str = "user"


class FactorCreateBody(BaseModel):
    name: str
    category: str = "momentum"
    formula: str | None = None
    universe: str = "CSI300"
    frequency: str = "daily"
    meta: dict[str, Any] = Field(default_factory=dict)


class FactorEvalImportBody(BaseModel):
    factor_id: str | None = None
    factor_name: str | None = None
    start_date: str
    end_date: str
    ic: float
    icir: float
    ic_win_rate: float = 0.0
    layer_annual: list[Any] = Field(default_factory=list)
    long_short_sharpe: float = 0.0
    turnover: float = 0.0
    ic_series: list[Any] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class BacktestImportBody(BaseModel):
    id: str | None = None
    name: str
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    start_date: str
    end_date: str
    universe: str = "CSI300"
    factor_ids: list[str] = Field(default_factory=list)
    result: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    monthly_returns: dict[str, Any] = Field(default_factory=dict)
    equity: list[dict[str, Any]] = Field(default_factory=list)
    trades: list[dict[str, Any]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class BacktestRunBody(BaseModel):
    factor_expression: str
    topk: int = 50
    n_drop: int = 5
    start: str | None = None
    end: str | None = None
    benchmark: str = "sh000300"
    universe: str = "csi300"
    name: str | None = None


class FactorEvaluateBody(BaseModel):
    start: str | None = None
    end: str | None = None
    force: bool = True


# ---- Selection cases ----


@router.get("/research/cases")
async def api_list_cases(symbol: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    return await case_svc.list_cases(symbol=symbol, limit=limit, offset=offset)


@router.get("/research/cases/{case_id}")
async def api_get_case(case_id: str) -> dict[str, Any]:
    d = await case_svc.get_case(case_id)
    if d is None:
        raise HTTPException(404, "selection case not found")
    return d


@router.post("/research/cases")
async def api_create_case(body: CaseCreateBody) -> dict[str, Any]:
    return await case_svc.create_selection_case(**body.model_dump())


@router.patch("/research/cases/{case_id}")
async def api_patch_case(case_id: str, body: CasePatchBody) -> dict[str, Any]:
    payload = body.model_dump(exclude_unset=True)
    operator = payload.pop("operator", "user")
    try:
        d = await case_svc.patch_selection_case(case_id, operator=operator, **payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if d is None:
        raise HTTPException(404, "selection case not found")
    return d


@router.get("/research/cases/{case_id}/factor-suggestions")
async def api_case_factor_suggestions(case_id: str, limit: int = 3) -> dict[str, Any]:
    d = await case_svc.get_case(case_id)
    if d is None:
        raise HTTPException(404, "selection case not found")
    payload = await case_svc.factor_suggestions_for_symbol(str(d.get("symbol") or ""), limit=limit)
    return {
        "symbol": payload.get("symbol") or d.get("symbol"),
        "trade_date": payload.get("trade_date"),
        "reason": payload.get("reason"),
        "by_contribution": payload.get("by_contribution") or [],
        "by_z": payload.get("by_z") or [],
        "overlap_ids": payload.get("overlap_ids") or [],
        "count": len(payload.get("by_z") or []) + len(payload.get("by_contribution") or []),
    }


@router.get("/research/factor-weights")
async def api_factor_weights(limit: int = 100) -> dict[str, Any]:
    """Latest learned factor weight snapshots (final_weight desc)."""
    from server.research.factor_weights import list_latest_factor_weights

    items = await list_latest_factor_weights(limit=limit)
    return {"items": items, "count": len(items)}


# ---- Factors ----


@router.get("/factors")
async def api_list_factors(
    limit: int = 200,
    offset: int = 0,
    origin: str | None = None,
    family: str | None = None,
    status: str | None = None,
    sort: str = "abs_ic",
) -> dict[str, Any]:
    """List factors. ``origin`` accepts a single value or comma-separated multi-value
    (e.g. ``auto_mined,llm_mined,alt_data``).
    """
    return await factor_svc.list_factors(
        limit=limit, offset=offset, origin=origin, family=family, status=status, sort=sort
    )


@router.get("/factors/overview")
async def api_factors_overview() -> dict[str, Any]:
    return await factor_svc.factors_overview()


@router.get("/factors/mining-logs")
async def api_list_mining_logs(
    limit: int = 100,
    offset: int = 0,
    job_run_id: str | None = None,
) -> dict[str, Any]:
    from server.research.factor_mining import list_mining_logs

    return await list_mining_logs(limit=limit, offset=offset, job_run_id=job_run_id)


@router.get("/factors/hit-stats")
async def api_factor_hit_stats() -> dict[str, Any]:
    """案例回检结果按因子维度统计命中率。"""
    return await case_svc.factor_hit_stats()


@router.get("/factors/{factor_id}")
async def api_get_factor(factor_id: str) -> dict[str, Any]:
    d = await factor_svc.get_factor(factor_id)
    if d is None:
        raise HTTPException(404, "factor not found")
    return d


@router.post("/factors/{factor_id}/evaluate")
async def api_evaluate_factor(factor_id: str, body: FactorEvaluateBody) -> dict[str, Any]:
    """Re-evaluate a factor on an explicit date window (call params; no .env)."""
    d = await factor_svc.get_factor(factor_id)
    if d is None:
        raise HTTPException(404, "factor not found")
    result = await factor_svc.evaluate_and_store_factor(
        d,
        force=body.force,
        start=body.start,
        end=body.end,
    )
    detail = await factor_svc.get_factor(factor_id)
    return {"result": result, "factor": detail}


@router.post("/factors")
async def api_create_factor(body: FactorCreateBody) -> dict[str, Any]:
    return await factor_svc.upsert_factor(**body.model_dump())


@router.post("/factors/evaluations/import")
async def api_import_factor_eval(body: FactorEvalImportBody) -> dict[str, Any]:
    try:
        data = body.model_dump()
        if not data.get("factor_id") and data.get("factor_name"):
            await factor_svc.upsert_factor(name=str(data["factor_name"]))
        return await factor_svc.import_evaluation(**data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---- Backtests ----


@router.get("/backtests")
async def api_list_backtests(limit: int = 50, offset: int = 0) -> dict[str, Any]:
    return await bt_svc.list_backtests(limit=limit, offset=offset)


@router.post("/backtests/cleanup-samples")
async def api_cleanup_sample_backtests() -> dict[str, Any]:
    """Soft-delete backtests tagged as non-research samples."""
    return await bt_svc.soft_delete_sample_backtests()


@router.post("/backtests/{backtest_id}/soft-delete")
async def api_soft_delete_backtest(backtest_id: str) -> dict[str, Any]:
    d = await bt_svc.soft_delete_backtest(backtest_id)
    if d is None:
        raise HTTPException(404, "backtest not found")
    return d


@router.get("/backtests/{backtest_id}")
async def api_get_backtest(backtest_id: str) -> dict[str, Any]:
    d = await bt_svc.get_backtest(backtest_id)
    if d is None:
        raise HTTPException(404, "backtest not found")
    return d


@router.post("/backtests/import")
async def api_import_backtest(body: BacktestImportBody) -> dict[str, Any]:
    return await bt_svc.import_backtest_package(body.model_dump())


@router.post("/backtests/run")
async def api_run_backtest(body: BacktestRunBody) -> dict[str, Any]:
    """Run real Qlib TopkDropout backtest (may take minutes)."""
    tr = await asyncio.to_thread(
        run_factor_backtest,
        factor_expression=body.factor_expression,
        topk=body.topk,
        n_drop=body.n_drop,
        start=body.start,
        end=body.end,
        benchmark=body.benchmark,
        universe=body.universe,
        name=body.name,
    )
    data = tr.data if isinstance(tr.data, dict) else {}
    if not data.get("ok") or not data.get("backtest_id"):
        raise HTTPException(400, detail=data.get("error") or tr.summary or "backtest failed")
    detail = await bt_svc.get_backtest(str(data["backtest_id"]))
    if detail is None:
        raise HTTPException(500, "backtest persisted but not found")
    detail["tool_summary"] = tr.summary
    return detail


# ---- Freshness (research-facing alias; plugins also expose /api/freshness) ----


@router.get("/research/freshness")
async def api_research_freshness() -> dict[str, Any]:
    return await fresh_svc.list_source_status()


# ---- T+1 predictions ----


@router.get("/predictions/daily")
async def api_predictions_daily(
    date: str = Query(..., description="YYYY-MM-DD predict_date"),
    side: str | None = None,
) -> dict[str, Any]:
    from datetime import date as date_cls

    from server.research.agent_predictions import list_daily_predictions

    try:
        day = date_cls.fromisoformat(str(date)[:10])
    except ValueError as exc:
        raise HTTPException(400, "invalid date") from exc
    return await list_daily_predictions(day=day, side=side)


@router.get("/predictions/dates")
async def api_predictions_dates(limit: int = Query(90, ge=1, le=365)) -> dict[str, Any]:
    from server.research.agent_predictions import list_prediction_dates

    return await list_prediction_dates(limit=limit)


@router.get("/predictions/latest")
async def api_predictions_latest(
    limit: int = 20,
    offset: int = 0,
    page: int | None = None,
    page_size: int | None = None,
    side: str | None = None,
) -> dict[str, Any]:
    from server.research.agent_predictions import latest_predictions_from_agent

    lim = int(page_size if page_size is not None else limit)
    off = int(offset)
    if page is not None and page >= 1:
        off = (page - 1) * lim
    agent_board = await latest_predictions_from_agent(limit=lim, offset=off, side=side)
    if agent_board is not None:
        return agent_board
    return await latest_predictions(limit=lim, offset=off, side=side)


@router.get("/predictions/stats")
async def api_predictions_stats(days: int = 30) -> dict[str, Any]:
    return await prediction_stats(days=days)


@router.get("/predictions/next-session")
async def api_predictions_next_session() -> dict[str, Any]:
    """Preview score_day → target_date and data readiness for manual T+1 generation."""
    return await asyncio.to_thread(preview_next_prediction_session)


class PredictionRunBody(BaseModel):
    date: str | None = None


@router.get("/predictions/run-status")
async def api_predictions_run_status() -> dict[str, Any]:
    return prediction_run_status()


@router.post("/predictions/run")
async def api_predictions_run(body: PredictionRunBody | None = None) -> dict[str, Any]:
    """Manual trigger: composite score + persist cards (still respects qlib freshness)."""
    date_s = body.date if body else None
    try:
        async with prediction_run_guard("manual"):
            result = await asyncio.to_thread(rank_by_composite, date_s=date_s)
            if result.get("skipped") or not result.get("ok"):
                reason = str(result.get("reason") or "skipped")
                prediction_run_note(ok=False, message=reason)
                return {
                    "ok": False,
                    "skipped": True,
                    "reason": result.get("reason"),
                    "table": format_prediction_table(result),
                    "result": result,
                }
            saved = await persist_prediction_cards(result)
            prediction_run_note(ok=True, message="ok")
            return {
                "ok": True,
                "skipped": False,
                "table": format_prediction_table(result),
                "cards": saved,
                "result": result,
            }
    except PredictionRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"预测生成失败：{exc}") from exc

# ---- Walk-forward prediction replay ----


@router.get("/predictions/replay")
async def api_predictions_replay_list(
    limit: int = 20,
    offset: int = 0,
    page: int | None = None,
    page_size: int | None = None,
) -> dict[str, Any]:
    from server.research import prediction_replay as pr

    lim = int(page_size if page_size is not None else limit)
    off = int(offset)
    if page is not None and page >= 1:
        off = (page - 1) * lim
    return await pr.list_replay_runs(limit=lim, offset=off)


@router.get("/predictions/replay/ab/{ab_group_id}")
async def api_predictions_replay_ab(ab_group_id: str) -> dict[str, Any]:
    from server.research import prediction_replay as pr

    row = await pr.compare_ab_group(ab_group_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ab group not found")
    return row


@router.delete("/predictions/replay/{run_id}")
async def api_predictions_replay_delete(run_id: str) -> dict[str, Any]:
    from server.research import prediction_replay as pr

    row = await pr.delete_replay_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="replay run not found")
    return row


@router.get("/predictions/replay/{run_id}")
async def api_predictions_replay_detail(run_id: str) -> dict[str, Any]:
    from server.research import prediction_replay as pr

    row = await pr.get_replay_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="replay run not found")
    return row


class ReplayRunBody(BaseModel):
    start: str
    end: str
    ab: bool = False
    ab_mode: str = "capital_flow"
    reweight_every: int = 20
    top_n: int = 20
    universe: str = "CSI300"
    replay_mode: str = "pit"
    ignore_created_at: bool = False
    factor_limit: int = 80
    dry_run_llm: bool = False


@router.get("/predictions/replay/{run_id}/agent-decisions")
async def api_predictions_replay_agent_decisions(
    run_id: str, limit: int = Query(200, ge=1, le=500)
) -> dict[str, Any]:
    from server.research.prediction_replay_agent import list_agent_decisions

    items = await list_agent_decisions(run_id, limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/predictions/replay")
async def api_predictions_replay_run(body: ReplayRunBody) -> dict[str, Any]:
    """Kick off walk-forward replay (may take minutes; runs in thread)."""
    from datetime import date as date_cls

    from server.research import prediction_replay as pr

    try:
        start = date_cls.fromisoformat(body.start[:10])
        end = date_cls.fromisoformat(body.end[:10])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad date: {exc}") from exc

    def _run() -> dict[str, Any]:
        mode = (body.replay_mode or "pit").strip().lower()
        if body.ignore_created_at:
            mode = "research"
        kw = dict(
            start=start,
            end=end,
            reweight_every=max(1, int(body.reweight_every)),
            top_n=max(1, int(body.top_n)),
            universe=body.universe or "CSI300",
            persist=True,
            replay_mode=mode,
            ignore_created_at=bool(body.ignore_created_at),
            factor_limit=max(1, min(int(body.factor_limit), 80)),
        )
        mode = (body.ab_mode or "capital_flow").strip().lower()
        if body.ab and mode == "agent":
            from server.research.prediction_replay_agent import run_factor_agent_ab

            return run_factor_agent_ab(**kw, dry_run_llm=bool(body.dry_run_llm))
        if body.ab:
            return pr.run_ab_replay(**kw)
        return pr.run_replay(**kw)

    try:
        result = await asyncio.to_thread(_run)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"replay failed: {exc}") from exc
    return {"ok": True, "result": result}


# ---- Signal-layer mechanical replay (no LLM) ----


def _parse_replay_date(raw: str, field: str) -> date:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(
            status_code=422,
            detail=f"{field} 不能为空，期望 YYYY-MM-DD",
        )
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"{field} 格式错误，期望 YYYY-MM-DD",
        ) from None


async def _latest_stock_trade_date() -> date:
    from server.market import snapshots as snap

    data = await snap.list_trade_dates(limit=1)
    items = data.get("items") or []
    if not items or not items[0].get("trade_date"):
        raise HTTPException(
            status_code=503,
            detail="无法获取最近交易日（stock_daily 无数据）",
        )
    return date.fromisoformat(str(items[0]["trade_date"])[:10])


async def _validate_signal_replay_dates(start: date, end: date) -> None:
    from server.trading import signal_replay as sr

    if end < start:
        raise HTTPException(
            status_code=422,
            detail="结束日期不能早于起始日期",
        )
    if (end - start).days > sr.MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"回放区间不能超过 {sr.MAX_RANGE_DAYS} 天",
        )
    latest = await _latest_stock_trade_date()
    if end > latest:
        raise HTTPException(
            status_code=422,
            detail=f"结束日期不能晚于最近交易日 {latest.isoformat()}",
        )


class SignalReplayBody(BaseModel):
    start: str
    end: str
    top_k: int = Field(4, ge=1, le=20)
    max_position_pct: float = Field(40.0, ge=5.0, le=100.0)
    initial_cash: float = Field(1_000_000.0, gt=0)
    universe: str = "CSI300"
    exit_mode: str = Field(
        "conservative",
        pattern="^(rebalance|rule_based|conservative|aggressive)$",
    )
    hold_days_max: int = Field(3, ge=1, le=60)
    take_profit_pct: float = Field(5.0, gt=0, le=100.0)
    stop_loss_pct: float = Field(2.5, gt=0, le=100.0)
    max_entries_per_day: int = Field(2, ge=1, le=20)
    market_filter: str = Field(
        "none",
        pattern="^(none|ma20|ma60|index_ma20|prediction_driven)$",
    )
    min_cash_reserve: float | None = Field(None, ge=0)
    hard_stop_pct: float = Field(10.0, gt=0, le=100.0)
    prediction_lookback_days: int = Field(5, ge=1, le=30)
    prediction_hit_threshold: float = Field(0.55, ge=0.0, le=1.0)
    prediction_min_samples: int = Field(10, ge=1, le=500)
    prediction_bull_threshold: float = Field(0.6, ge=0.0, le=1.0)
    trailing_enabled: bool = False
    trail_activate_pct: float = Field(2.0, gt=0, le=100.0)
    trail_pct: float = Field(1.5, gt=0, le=100.0)
    decision_mode: str = Field("mechanical", pattern="^(mechanical|llm)$")
    llm_model: str | None = Field(None, max_length=128)


@router.post("/research/signal-replay")
async def api_signal_replay_start(body: SignalReplayBody) -> dict[str, Any]:
    from uuid import uuid4

    from server.trading import signal_replay as sr
    from server.trading.replay_process import can_start_replay, spawn_replay

    start = _parse_replay_date(body.start, "start")
    end = _parse_replay_date(body.end, "end")
    await _validate_signal_replay_dates(start, end)

    if not await can_start_replay():
        raise HTTPException(
            status_code=409,
            detail="signal replay already running (max concurrent workers reached)",
        )

    run_id = uuid4().hex
    params = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "top_k": int(body.top_k),
        "max_position_pct": float(body.max_position_pct),
        "initial_cash": float(body.initial_cash),
        "universe": body.universe or "CSI300",
        "exit_mode": body.exit_mode,
        "hold_days_max": int(body.hold_days_max),
        "take_profit_pct": float(body.take_profit_pct),
        "stop_loss_pct": float(body.stop_loss_pct),
        "max_entries_per_day": int(body.max_entries_per_day),
        "market_filter": body.market_filter,
        "min_cash_reserve": float(body.min_cash_reserve) if body.min_cash_reserve is not None else None,
        "hard_stop_pct": float(body.hard_stop_pct),
        "prediction_lookback_days": int(body.prediction_lookback_days),
        "prediction_hit_threshold": float(body.prediction_hit_threshold),
        "prediction_min_samples": int(body.prediction_min_samples),
        "prediction_bull_threshold": float(body.prediction_bull_threshold),
        "trailing_enabled": bool(body.trailing_enabled),
        "trail_activate_pct": float(body.trail_activate_pct),
        "trail_pct": float(body.trail_pct),
        "decision_mode": body.decision_mode,
        "llm_model": body.llm_model,
    }
    from server.trading.replay_llm import knowledge_contamination_risk, parse_knowledge_cutoff

    params["contamination_risk"] = knowledge_contamination_risk(start)
    params["knowledge_cutoff"] = parse_knowledge_cutoff().isoformat()
    await sr.create_run_record(run_id, params=params)
    spawn_replay(run_id, params)
    return {"run_id": run_id}


@router.get("/research/signal-replay")
async def api_signal_replay_list(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=10, le=100),
) -> dict[str, Any]:
    from server.trading import signal_replay as sr

    return await sr.list_signal_replay_runs(page=page, page_size=page_size)


@router.get("/research/signal-replay/llm-models")
async def api_signal_replay_llm_models() -> dict[str, Any]:
    from server.config import get_settings

    settings = get_settings()
    items = settings.llm_model_choices()
    return {
        "default": settings.llm_model,
        "items": [{"id": m, "label": m} for m in items],
    }


@router.get("/research/signal-replay/compare")
async def api_signal_replay_compare(
    run_a: str = Query(..., min_length=8),
    run_b: str = Query(..., min_length=8),
) -> dict[str, Any]:
    from server.trading import signal_replay as sr
    from server.trading.replay_llm import compare_runs_summary

    a = await sr.get_signal_replay_run(run_a, page=1, page_size=1)
    b = await sr.get_signal_replay_run(run_b, page=1, page_size=1)
    if a is None or b is None:
        raise HTTPException(status_code=404, detail="one or both runs not found")
    return compare_runs_summary(a, b)


@router.get("/research/signal-replay/{run_id}")
async def api_signal_replay_detail(
    run_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=10, le=100),
) -> dict[str, Any]:
    from server.trading import signal_replay as sr

    row = await sr.get_signal_replay_run(run_id, page=page, page_size=page_size)
    if row is None:
        raise HTTPException(status_code=404, detail="signal replay run not found")
    return row


@router.delete("/research/signal-replay/{run_id}")
async def api_signal_replay_delete(run_id: str) -> dict[str, Any]:
    from server.trading import signal_replay as sr

    row = await sr.delete_signal_replay_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="signal replay run not found")
    return row


@router.get("/research/signal-replay/{run_id}/decisions")
async def api_signal_replay_decisions(run_id: str, limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
    from server.trading.replay_llm import list_replay_decisions

    items = await list_replay_decisions(run_id, limit=limit)
    return {"run_id": run_id, "items": items, "count": len(items)}


@router.get("/research/signal-replay-matrix")
async def api_signal_replay_matrix_list() -> dict[str, Any]:
    from server.trading.replay_matrix import list_matrix_manifests

    items = list_matrix_manifests()
    return {"items": items, "total": len(items)}


@router.get("/research/signal-replay-matrix/{matrix_id}")
async def api_signal_replay_matrix_detail(matrix_id: str) -> dict[str, Any]:
    from server.trading.replay_matrix import build_matrix_comparison

    row = await build_matrix_comparison(matrix_id)
    if row is None:
        raise HTTPException(status_code=404, detail="matrix not found")
    return row
