"""Roles REST API (list / get / reload)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from server.core.roles import (
    BUILTIN_ORDER,
    RoleDef,
    get_role,
    load_roles,
    role_public_dict,
)

router = APIRouter(prefix="/api/roles", tags=["roles"])


class RoleUpdate(BaseModel):
    """In-memory enable toggle for M3; YAML remains source of truth for builtins."""

    enabled: bool | None = None
    system_prompt: str | None = None
    model: str | None = None
    max_iterations: int | None = Field(default=None, ge=1, le=50)


_overrides: dict[str, dict[str, Any]] = {}


def _apply_overrides(role: RoleDef) -> RoleDef:
    ov = _overrides.get(role.id) or {}
    data = role.model_dump()
    data.update({k: v for k, v in ov.items() if v is not None})
    return RoleDef.model_validate(data)


@router.get("")
async def list_roles() -> dict[str, Any]:
    reg = load_roles()
    items = [_apply_overrides(r) for r in reg.list()]
    # builtin first in canonical order
    order = {rid: i for i, rid in enumerate(BUILTIN_ORDER)}
    items.sort(key=lambda r: (0 if r.builtin else 1, order.get(r.id, 99), r.name))
    return {
        "items": [role_public_dict(r) for r in items],
        "count": len(items),
        "loaded_at": reg.loaded_at,
    }


@router.get("/{role_id}")
async def get_role_api(role_id: str) -> dict[str, Any]:
    try:
        role = _apply_overrides(get_role(role_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return role_public_dict(role)


@router.post("/reload")
async def reload_roles() -> dict[str, Any]:
    reg = load_roles(force=True)
    return {"ok": True, "count": len(reg.roles), "loaded_at": reg.loaded_at}


@router.patch("/{role_id}")
async def patch_role(role_id: str, body: RoleUpdate) -> dict[str, Any]:
    try:
        get_role(role_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    cur = _overrides.get(role_id, {})
    patch = body.model_dump(exclude_none=True)
    cur.update(patch)
    _overrides[role_id] = cur
    return role_public_dict(_apply_overrides(get_role(role_id)))
