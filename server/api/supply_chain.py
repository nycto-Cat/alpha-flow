"""Supply-chain facts REST API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.knowledge import supply_chain_extract as sc

router = APIRouter(prefix="/api", tags=["supply-chain"])


class ExtractBody(BaseModel):
    symbol: str
    force: bool = False


class StatusBody(BaseModel):
    status: str = Field(..., description="confirmed|rejected|pending")


class GroupStatusBody(BaseModel):
    fact_ids: list[str] = Field(..., min_length=1)
    status: str = Field(..., description="confirmed|rejected")


@router.get("/supply-chain")
async def api_list_supply_chain(
    symbol: str | None = None,
    direction: str = "both",
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    items = await sc.list_facts(symbol=symbol, direction=direction, status=status, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/supply-chain/pending")
async def api_list_pending(limit: int = 100) -> dict[str, Any]:
    """Pending confirmation grouped by counterparty (multi-evidence per group)."""
    return await sc.list_pending_groups(limit=limit)


@router.post("/supply-chain/pending/group-status")
async def api_set_group_status(body: GroupStatusBody) -> dict[str, Any]:
    try:
        return await sc.set_group_status(body.fact_ids, body.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/supply-chain/{fact_id}/status")
async def api_set_status(fact_id: str, body: StatusBody) -> dict[str, Any]:
    try:
        row = await sc.set_fact_status(fact_id, body.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="fact not found")
    return row


@router.post("/supply-chain/extract")
async def api_extract(body: ExtractBody) -> dict[str, Any]:
    return await sc.extract_symbol(body.symbol)
