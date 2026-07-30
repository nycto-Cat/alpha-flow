"""Simulation / paper trade correction API (safe price fixes)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.trading.engine import OrderError
from server.trading.price_correction import correct_trade_price, list_price_corrections

router = APIRouter(prefix="/api/simulation", tags=["simulation"])


class CorrectPriceBody(BaseModel):
    new_price: float = Field(gt=0)
    reason: str = Field(min_length=1, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=64)


@router.post("/trades/{trade_id}/correct_price")
async def api_correct_trade_price(trade_id: str, body: CorrectPriceBody) -> dict[str, Any]:
    try:
        return await correct_trade_price(
            trade_id,
            new_price=body.new_price,
            reason=body.reason.strip(),
            operator="local",
            idempotency_key=body.idempotency_key,
        )
    except OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.get("/corrections")
async def api_list_corrections(
    limit: int = Query(100, ge=1, le=300),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await list_price_corrections(limit=limit, offset=offset)
