"""Tool permission scopes — server-side enforcement."""

from __future__ import annotations

import logging
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from server.storage.db import get_session_factory
from server.storage.models import ScopeViolation

logger = logging.getLogger(__name__)

ToolScope = Literal["read_data", "write_db", "run_command", "network"]

ALL_SCOPES: frozenset[str] = frozenset({"read_data", "write_db", "run_command", "network"})

DEFAULT_ROLE_SCOPES: dict[str, frozenset[str]] = {
    "strategy_manager": frozenset({"read_data", "write_db", "network"}),
    "data_analyst": frozenset({"read_data", "write_db", "network"}),
    "fundamental_researcher": frozenset({"read_data", "network"}),
    "technical_analyst": frozenset({"read_data", "network"}),
    "quant_researcher": frozenset({"read_data", "write_db", "network"}),
    "sentiment_monitor": frozenset({"read_data", "network"}),
    "risk_officer": frozenset({"read_data"}),
}

# Explicit overrides for tools that mutate state or run external commands.
TOOL_SCOPE_OVERRIDES: dict[str, ToolScope] = {
    "assign_tag": "write_db",
    "remove_tag": "write_db",
    "add_watchlist": "write_db",
    "remove_watchlist": "write_db",
    "run_backtest": "write_db",
    "run_factor_backtest": "write_db",
    "mine_factors": "write_db",
    "evaluate_factor": "write_db",
    "seed_alt_factors": "write_db",
    "persist_expression_evaluation": "write_db",
}

_tool_scope_registry: dict[str, str] = {}


def register_tool_scope(name: str, scope: ToolScope) -> None:
    _tool_scope_registry[name] = scope


def register_tool_scopes(mapping: dict[str, ToolScope]) -> None:
    for k, v in mapping.items():
        register_tool_scope(k, v)


def get_tool_scope(tool_name: str, *, declared: ToolScope | None = None) -> str:
    if declared:
        return declared
    if tool_name in TOOL_SCOPE_OVERRIDES:
        return TOOL_SCOPE_OVERRIDES[tool_name]
    return _tool_scope_registry.get(tool_name, "read_data")


def role_effective_scopes(role_id: str, allowed_scopes: list[str] | None) -> frozenset[str]:
    if allowed_scopes:
        return frozenset(allowed_scopes)
    return DEFAULT_ROLE_SCOPES.get(role_id, frozenset({"read_data"}))


def validate_role_tool_scopes(role_id: str, allowed_tools: list[str], allowed_scopes: list[str]) -> list[str]:
    """Return warning messages for tools outside role scope (startup load)."""
    warnings: list[str] = []
    scopes = role_effective_scopes(role_id, allowed_scopes or None)
    for tool in allowed_tools:
        ts = get_tool_scope(tool)
        if ts not in scopes:
            warnings.append(
                f"role {role_id}: tool {tool} requires scope {ts} not in {sorted(scopes)}"
            )
    return warnings


def check_tool_scope(tool: str, role_id: str, *, allowed_scopes: list[str] | None = None) -> str | None:
    """Return required scope if denied, else None."""
    required = get_tool_scope(tool)
    scopes = role_effective_scopes(role_id, allowed_scopes)
    if required in scopes:
        return None
    return required


async def record_scope_violation(
    *,
    agent: str,
    tool: str,
    required_scope: str,
    role_scopes: list[str],
) -> None:
    try:
        factory = get_session_factory()
        async with factory() as db:
            db.add(
                ScopeViolation(
                    id=uuid4().hex,
                    agent=agent,
                    tool=tool,
                    required_scope=required_scope,
                    role_scopes=list(role_scopes),
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("scope_violation write failed: %s", exc)


def scope_matrix(roles: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for role in roles:
        rid = getattr(role, "id", role.get("id"))
        scopes = sorted(role_effective_scopes(rid, getattr(role, "allowed_scopes", None) or role.get("allowed_scopes")))
        tools = getattr(role, "allowed_tools", None) or role.get("allowed_tools") or []
        tool_scopes = {t: get_tool_scope(t) for t in tools}
        rows.append({"role_id": rid, "scopes": scopes, "tools": tool_scopes})
    return rows
