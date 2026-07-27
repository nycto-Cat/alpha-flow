"""Paper trading REST API."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.trading import engine as te

router = APIRouter(prefix="/api/paper", tags=["paper"])


class OrderBody(BaseModel):
    symbol: str = Field(min_length=1)
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0)
    price: float | None = Field(default=None, gt=0)
    card_id: str | None = None
    note: str | None = None
    account_id: str | None = None


@router.post("/orders")
async def api_place_order(body: OrderBody) -> dict[str, Any]:
    try:
        return await te.place_order(
            account_id=body.account_id,
            symbol=body.symbol,
            side=body.side,
            quantity=body.quantity,
            price=body.price,
            card_id=body.card_id,
            note=body.note,
        )
    except te.OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.get("/account")
async def api_account(account_id: str | None = None) -> dict[str, Any]:
    try:
        return await te.account_summary(account_id)
    except te.OrderError as exc:
        raise HTTPException(status_code=404, detail=exc.to_dict()) from exc


@router.get("/orders")
async def api_list_orders(
    symbol: str | None = None,
    days: int = Query(90, ge=1, le=730),
    limit: int = Query(200, ge=1, le=500),
    account_id: str | None = None,
) -> dict[str, Any]:
    items = await te.list_orders(account_id=account_id, symbol=symbol, days=days, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/positions")
async def api_positions(account_id: str | None = None) -> dict[str, Any]:
    items = await te.list_positions_paper(account_id)
    return {"items": items, "count": len(items)}


@router.get("/equity")
async def api_equity(
    days: int = Query(120, ge=7, le=730),
    account_id: str | None = None,
) -> dict[str, Any]:
    items = await te.equity_curve(account_id=account_id, days=days)
    return {"items": items, "count": len(items)}


@router.get("/symbols")
async def api_symbol_search(q: str = Query("", max_length=32)) -> dict[str, Any]:
    items = await te.search_symbols(q)
    return {"items": items, "count": len(items)}


@router.post("/settle")
async def api_settle(account_id: str | None = None) -> dict[str, Any]:
    """Manual settle (same as 15:45 job)."""
    return await te.settle_daily(account_id=account_id)
