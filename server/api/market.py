"""Market visualization APIs (close matrix, stock search)."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from server.market.close_matrix import (
    DEFAULT_ALL_PAGE_SIZE,
    MAX_ALL_PAGE_SIZE,
    MAX_RANGE_DAYS,
    MAX_SYMBOLS,
    fetch_close_matrix,
    is_all_symbols,
    parse_symbol_list,
    validate_date_range,
)
from server.trading import engine as te

router = APIRouter(prefix="/api/market", tags=["market"])


def _parse_iso(value: str, field: str) -> date:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{field} 格式错误，应为 YYYY-MM-DD") from exc


@router.get("/close-matrix")
async def api_close_matrix(
    start: str = Query(...),
    end: str = Query(...),
    symbols: str | None = Query(
        None,
        description="comma-separated 6-digit codes; omit or 'all' for entire market",
    ),
    offset: int = Query(0, ge=0, description="all-mode page offset"),
    limit: int = Query(
        DEFAULT_ALL_PAGE_SIZE,
        ge=1,
        le=MAX_ALL_PAGE_SIZE,
        description="all-mode page size",
    ),
) -> dict[str, Any]:
    start_d = _parse_iso(start, "start")
    end_d = _parse_iso(end, "end")
    try:
        validate_date_range(start_d, end_d)
    except ValueError as exc:
        msg = str(exc)
        if "exceeds" in msg:
            raise HTTPException(status_code=422, detail=f"区间不能超过 {MAX_RANGE_DAYS} 自然日") from exc
        raise HTTPException(status_code=422, detail="结束日期不能早于起始日期") from exc

    warnings: list[str] = []
    if is_all_symbols(symbols):
        try:
            payload = await fetch_close_matrix(None, start_d, end_d, offset=offset, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return payload

    valid, invalid = parse_symbol_list(symbols or "")
    if not valid:
        raise HTTPException(status_code=422, detail="至少需要 1 只有效股票代码，或省略 symbols 查看全部")
    if len(valid) > MAX_SYMBOLS:
        raise HTTPException(status_code=422, detail=f"筛选模式最多 {MAX_SYMBOLS} 只股票")

    try:
        payload = await fetch_close_matrix(valid, start_d, end_d)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if invalid:
        warnings.append(f"已忽略无效代码: {', '.join(invalid[:10])}")
    if warnings:
        payload["warnings"] = warnings
    return payload


@router.get("/search-stocks")
async def api_search_stocks(
    q: str = Query("", min_length=0),
    limit: int = Query(10, ge=1, le=30),
) -> dict[str, Any]:
    term = (q or "").strip()
    if not term:
        return {"items": []}
    rows = await te.search_symbols(term, limit=limit)
    return {
        "items": [
            {"code": str(r.get("symbol") or ""), "name": str(r.get("name") or "")}
            for r in rows
            if r.get("symbol")
        ]
    }
