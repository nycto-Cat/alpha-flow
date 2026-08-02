"""Hot-reloadable agent role definitions from agents/*.yaml."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from server.config import ROOT_DIR

logger = logging.getLogger(__name__)

AGENTS_DIR = ROOT_DIR / "agents"


class RoleDef(BaseModel):
    id: str
    name: str
    builtin: bool = True
    description: str = ""
    system_prompt_file: str | None = None
    model: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    allowed_scopes: list[str] = Field(default_factory=list)
    memory_policy: dict[str, list[str]] = Field(default_factory=dict)
    can_delegate_to: list[str] = Field(default_factory=list)
    max_iterations: int = 10
    output_schema: str | None = None
    color: str = "accent"
    enabled: bool = True
    # Absolute prompt text resolved at load time
    system_prompt: str = ""


@dataclass
class RoleRegistry:
    roles: dict[str, RoleDef] = field(default_factory=dict)
    loaded_at: float = 0.0
    fingerprint: str = ""

    def get(self, role_id: str) -> RoleDef | None:
        return self.roles.get(role_id)

    def list(self, *, builtin_only: bool = False) -> list[RoleDef]:
        items = list(self.roles.values())
        if builtin_only:
            items = [r for r in items if r.builtin]
        return sorted(items, key=lambda r: (not r.builtin, r.name))


_registry = RoleRegistry()


def _dir_fingerprint(path: Path) -> str:
    parts: list[str] = []
    if not path.exists():
        return ""
    for p in sorted(path.rglob("*")):
        if p.is_file() and p.suffix in {".yaml", ".yml", ".md"}:
            st = p.stat()
            parts.append(f"{p.relative_to(path)}:{st.st_mtime_ns}:{st.st_size}")
    return "|".join(parts)


def load_roles(*, force: bool = False) -> RoleRegistry:
    """Load/reload agents/*.yaml when files change (hot reload)."""
    global _registry
    from server.core.tool_scopes import (
        DEFAULT_ROLE_SCOPES,
        role_effective_scopes,
        validate_role_tool_scopes,
    )

    fp = _dir_fingerprint(AGENTS_DIR)
    if not force and _registry.roles and fp == _registry.fingerprint:
        return _registry

    roles: dict[str, RoleDef] = {}
    if AGENTS_DIR.exists():
        for yaml_path in sorted(AGENTS_DIR.glob("*.yaml")):
            raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            role = RoleDef.model_validate(raw)
            if role.allowed_scopes:
                max_scopes = DEFAULT_ROLE_SCOPES.get(role.id, frozenset({"read_data"}))
                extra = set(role.allowed_scopes) - max_scopes
                if extra:
                    logger.warning(
                        "role %s allowed_scopes %s exceed default max %s — clamping",
                        role.id,
                        sorted(extra),
                        sorted(max_scopes),
                    )
                    role.allowed_scopes = [s for s in role.allowed_scopes if s in max_scopes]
            prompt = ""
            if role.system_prompt_file:
                prompt_path = AGENTS_DIR / role.system_prompt_file
                if prompt_path.exists():
                    prompt = prompt_path.read_text(encoding="utf-8").strip()
            role.system_prompt = prompt
            scopes = sorted(role_effective_scopes(role.id, role.allowed_scopes or None))
            for msg in validate_role_tool_scopes(role.id, role.allowed_tools, role.allowed_scopes):
                logger.warning(msg)
            roles[role.id] = role

    _registry = RoleRegistry(roles=roles, loaded_at=time.time(), fingerprint=fp)
    return _registry


def get_role(role_id: str) -> RoleDef:
    reg = load_roles()
    role = reg.get(role_id)
    if role is None:
        raise KeyError(f"unknown role: {role_id}")
    return role


def role_public_dict(role: RoleDef) -> dict[str, Any]:
    from server.core.tool_scopes import role_effective_scopes

    return {
        "id": role.id,
        "name": role.name,
        "builtin": role.builtin,
        "description": role.description,
        "model": role.model,
        "allowed_tools": role.allowed_tools,
        "allowed_scopes": sorted(role_effective_scopes(role.id, role.allowed_scopes or None)),
        "memory_policy": role.memory_policy,
        "can_delegate_to": role.can_delegate_to,
        "max_iterations": role.max_iterations,
        "output_schema": role.output_schema,
        "color": role.color,
        "enabled": role.enabled,
        "system_prompt": role.system_prompt,
    }


BUILTIN_ORDER = [
    "strategy_manager",
    "data_analyst",
    "fundamental_researcher",
    "technical_analyst",
    "quant_researcher",
    "sentiment_monitor",
    "risk_officer",
]
