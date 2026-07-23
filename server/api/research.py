"""Research verification REST API (M7 / plan §7)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.research import backtests as bt_svc
from server.research import cases as case_svc
from server.research import factors as factor_svc
from server.research import freshness as fresh_svc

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


@router.get("/backtests/{backtest_id}")
async def api_get_backtest(backtest_id: str) -> dict[str, Any]:
    d = await bt_svc.get_backtest(backtest_id)
    if d is None:
        raise HTTPException(404, "backtest not found")
    return d


@router.post("/backtests/import")
async def api_import_backtest(body: BacktestImportBody) -> dict[str, Any]:
    return await bt_svc.import_backtest_package(body.model_dump())


# ---- Freshness (research-facing alias; plugins also expose /api/freshness) ----


@router.get("/research/freshness")
async def api_research_freshness() -> dict[str, Any]:
    return await fresh_svc.list_source_status()
