"""Boards & tags REST API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.market import boards as board_svc
from server.market import tags as tag_svc

router = APIRouter(prefix="/api", tags=["classification"])


class AssignTagBody(BaseModel):
    symbols: list[str]
    tag: str
    reason: str | None = None
    created_by: str = "user"


class RemoveTagBody(BaseModel):
    symbols: list[str]
    tag: str


class TagUpdateBody(BaseModel):
    name: str | None = None
    color: str | None = None
    description: str | None = None


class TagCreateBody(BaseModel):
    name: str
    color: str | None = None
    description: str | None = None
    created_by: str = "user"


@router.get("/boards")
async def api_list_boards(type: str | None = None, keyword: str | None = None) -> dict[str, Any]:
    return await board_svc.list_boards(board_type=type, keyword=keyword)


@router.get("/boards/{board}/members")
async def api_board_members(board: str, limit: int = 500) -> dict[str, Any]:
    data = await board_svc.list_board_members(board, limit=limit)
    if not data.get("ok"):
        raise HTTPException(404, data.get("error") or "board not found")
    return data


@router.get("/tags")
async def api_list_tags() -> dict[str, Any]:
    return await tag_svc.list_tags()


@router.post("/tags")
async def api_create_tag(body: TagCreateBody) -> dict[str, Any]:
    row = await tag_svc.get_or_create_tag(
        body.name, created_by=body.created_by, color=body.color, description=body.description
    )
    return tag_svc.tag_to_dict(row)


@router.patch("/tags/{tag_id}")
async def api_update_tag(tag_id: str, body: TagUpdateBody) -> dict[str, Any]:
    d = await tag_svc.update_tag(
        tag_id, name=body.name, color=body.color, description=body.description
    )
    if d is None:
        raise HTTPException(404, "tag not found")
    return d


@router.delete("/tags/{tag_id}")
async def api_delete_tag(tag_id: str) -> dict[str, Any]:
    ok = await tag_svc.delete_tag(tag_id)
    if not ok:
        raise HTTPException(404, "tag not found")
    return {"ok": True}


@router.get("/tags/{tag}/members")
async def api_tag_members(tag: str) -> dict[str, Any]:
    data = await tag_svc.query_by_tag(tag)
    if not data.get("ok"):
        raise HTTPException(404, data.get("error") or "tag not found")
    return data


@router.post("/tags/assign")
async def api_assign_tag(body: AssignTagBody) -> dict[str, Any]:
    data = await tag_svc.assign_tag(
        body.symbols, body.tag, reason=body.reason, created_by=body.created_by
    )
    if not data.get("ok"):
        raise HTTPException(400, data.get("error") or "assign failed")
    return data


@router.post("/tags/remove")
async def api_remove_tag(body: RemoveTagBody) -> dict[str, Any]:
    return await tag_svc.remove_tag(body.symbols, body.tag)


@router.get("/stocks/{symbol}/classification")
async def api_stock_classification(symbol: str) -> dict[str, Any]:
    boards = await board_svc.boards_for_symbol(symbol)
    tags = await tag_svc.tags_for_symbol(symbol)
    return {"symbol": symbol, "boards": boards, "tags": tags}
