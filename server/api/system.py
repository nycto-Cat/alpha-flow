"""System endpoints — LLM budget, scope matrix."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from server.config import get_settings
from server.core.llm_budget import budget_snapshot, resume_llm_budget
from server.core.roles import load_roles
from server.core.tool_scopes import scope_matrix

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/llm-budget")
async def api_llm_budget() -> dict[str, Any]:
    return await budget_snapshot(get_settings())


@router.post("/llm-budget/resume")
async def api_llm_budget_resume() -> dict[str, Any]:
    state = await resume_llm_budget(operator="ui")
    snap = await budget_snapshot(get_settings())
    return {"state": state, **snap}


@router.get("/scope-matrix")
async def api_scope_matrix() -> dict[str, Any]:
    roles = load_roles().list()
    return {"roles": scope_matrix(roles)}
