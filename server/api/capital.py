"""Capital-flow REST API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from server.market import capital_flow as cf

router = APIRouter(prefix="/api/capital", tags=["capital"])


@router.get("/rank")
async def api_capital_rank(
    scope: str = Query("industry", description="industry|board|stock"),
    days: int | None = Query(None, description="1|3|5|10；与 start/end 二选一"),
    start: str | None = Query(None, description="YYYY-MM-DD；与 days 二选一"),
    end: str | None = Query(None, description="YYYY-MM-DD；与 days 二选一"),
    top_n: int = Query(20, ge=1, le=2000),
) -> dict[str, Any]:
    use_range = bool(start or end)
    if use_range and days is not None:
        raise HTTPException(422, "start/end and days are mutually exclusive")
    if use_range and not (start and end):
        raise HTTPException(422, "start and end are both required for range mode")
    data = await cf.rank_flow(
        scope=scope,
        days=1 if (days is None and not use_range) else days,
        start=start,
        end=end,
        top_n=top_n,
    )
    if not data.get("ok"):
        err = data.get("error") or "rank failed"
        status = 422 if "exceeds" in err or "required" in err or "must be" in err else 400
        raise HTTPException(status, err)
    return data


@router.get("/cumulative")
async def api_capital_cumulative(
    scope: str = Query("industry", description="industry|board|stock|market"),
    keys: str = Query("", description="逗号分隔；最多 8 个；scope=market 时固定 ALL"),
    start: str = Query(..., description="YYYY-MM-DD"),
    end: str = Query(..., description="YYYY-MM-DD"),
) -> dict[str, Any]:
    data = await cf.cumulative_flow(scope, keys, start=start, end=end)
    if not data.get("ok"):
        err = data.get("error") or "cumulative failed"
        status = 422 if data.get("code") == "keys_limit" or "exceeds" in err or "required" in err else 400
        raise HTTPException(status, err)
    return data


@router.get("/market-trend")
async def api_market_trend(
    days: int = Query(20, ge=1, le=250),
) -> dict[str, Any]:
    return await cf.market_trend(days=days)


@router.get("/flow")
async def api_capital_flow(
    scope: str = Query(..., description="stock|industry|board|market"),
    key: str = Query(..., description="股票代码/行业名/板块名/ALL"),
    days: int = Query(20, ge=1, le=250),
) -> dict[str, Any]:
    return await cf.query_flow(scope, key, days=days)


@router.get("/rotation")
async def api_capital_rotation(
    mode: str = Query("snapshot", description="snapshot|pairs|streaks"),
    days: int | None = Query(None, description="snapshot:1|3|5|10；pairs:默认60"),
    top_n: int = Query(5, ge=1, le=20),
) -> dict[str, Any]:
    from server.research import capital_rotation as rot

    data = await rot.capital_rotation(mode, days=days, top_n=top_n)
    if not data.get("ok"):
        raise HTTPException(400, data.get("error") or "rotation failed")
    return data


@router.get("/divergence")
async def api_capital_divergence(
    days: int = Query(5, ge=5, le=20),
    top_n: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    from server.research import flow_divergence as fd

    return await fd.query_flow_divergence(days=days, top_n=top_n)
