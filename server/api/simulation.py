"""Simulation / paper state correction API (immutable trade records)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.trading.engine import OrderError
from server.trading.state_correction import (
    correct_cash,
    correct_position_cost,
    list_state_corrections,
    reconcile_account_cash,
)

router = APIRouter(prefix="/api/simulation", tags=["simulation"])


class CorrectCostBody(BaseModel):
    new_cost_price: float = Field(gt=0)
    reason: str = Field(min_length=1, max_length=2000)
    expected_cost_price: float = Field(gt=0)


class CorrectCashBody(BaseModel):
    new_cash: float = Field(ge=0)
    reason: str = Field(min_length=1, max_length=2000)
    expected_cash: float = Field(ge=0)


@router.post("/positions/{symbol}/correct_cost")
async def api_correct_position_cost(
    symbol: str,
    body: CorrectCostBody,
    account_id: str | None = Query(default=None),
) -> dict[str, Any]:
    if not account_id:
        raise HTTPException(status_code=400, detail={"ok": False, "message": "account_id 必填"})
    try:
        return await correct_position_cost(
            account_id,
            symbol,
            new_cost_price=body.new_cost_price,
            reason=body.reason.strip(),
            expected_cost_price=body.expected_cost_price,
            operator="local",
        )
    except OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.post("/account/correct_cash")
async def api_correct_cash(
    body: CorrectCashBody,
    account_id: str | None = Query(default=None),
) -> dict[str, Any]:
    if not account_id:
        raise HTTPException(status_code=400, detail={"ok": False, "message": "account_id 必填"})
    try:
        return await correct_cash(
            account_id,
            new_cash=body.new_cash,
            reason=body.reason.strip(),
            expected_cash=body.expected_cash,
            operator="local",
        )
    except OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.get("/corrections")
async def api_list_corrections(
    account_id: str | None = Query(default=None),
    limit: int = Query(100, ge=1, le=300),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await list_state_corrections(account_id=account_id, limit=limit, offset=offset)


@router.get("/reconcile")
async def api_reconcile(account_id: str | None = Query(default=None)) -> dict[str, Any]:
    try:
        return await reconcile_account_cash(account_id)
    except OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
