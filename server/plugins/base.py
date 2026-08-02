"""Plugin interface contract (plan §3.1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from server.core.tools import ToolResult

Category = Literal["data", "compute", "news", "execution", "notify"]
PluginStatus = Literal["planned", "stub", "active"]
ToolScope = Literal["read_data", "write_db", "run_command", "network"]


class PluginSpec(BaseModel):
    name: str
    version: str = "0.1.0"
    category: Category
    description: str
    env_keys: list[str] = Field(default_factory=list)
    status: PluginStatus = "planned"
    enabled_by_default: bool = True


class Tool(BaseModel):
    """Tool metadata exposed to agents / OpenAI tool schema."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    scope: ToolScope = "read_data"


class FreshnessReport(BaseModel):
    source: str
    category: str  # quote / news / announcement / fundamental / compute / notify
    last_success_at: datetime | None = None
    last_data_asof: datetime | None = None
    status: Literal["fresh", "stale", "down", "n/a"] = "n/a"
    detail: str = ""

    def age_minutes(self, now: datetime | None = None) -> float | None:
        if self.last_data_asof is None:
            return None
        now = now or datetime.now(timezone.utc)
        asof = self.last_data_asof
        if asof.tzinfo is None:
            asof = asof.replace(tzinfo=timezone.utc)
        return max(0.0, (now - asof).total_seconds() / 60.0)


ToolHandler = Callable[..., ToolResult]


class AlphaFlowPlugin(ABC):
    spec: PluginSpec

    @abstractmethod
    def tools(self) -> list[Tool]:
        """Declare tools this plugin contributes."""

    @abstractmethod
    def handlers(self) -> dict[str, ToolHandler]:
        """Map tool name → callable returning ToolResult."""

    @abstractmethod
    def healthcheck(self) -> bool:
        """True if plugin is operational for its declared status."""

    @abstractmethod
    def freshness(self) -> FreshnessReport:
        """Report last success / data-asof for freshness monitoring."""

    def missing_env(self, env: dict[str, str] | None = None) -> list[str]:
        """Return env keys that are required but empty."""
        import os

        source = env if env is not None else os.environ
        missing: list[str] = []
        for key in self.spec.env_keys:
            val = (source.get(key) or "").strip()
            if not val:
                missing.append(key)
        return missing

    def openai_tool_schemas(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for t in self.tools():
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters
                        or {"type": "object", "properties": {}, "required": []},
                    },
                }
            )
        return out
