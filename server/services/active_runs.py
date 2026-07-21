"""In-memory active run buffer for WS reconnect snapshots (M2)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ActiveRun:
    session_id: str
    events: list[dict[str, Any]] = field(default_factory=list)
    assistant_buffer: str = ""
    status: str = "running"  # running | done | aborted | error
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ActiveRunStore:
    def __init__(self) -> None:
        self._runs: dict[str, ActiveRun] = {}
        self._guard = asyncio.Lock()

    async def start(self, session_id: str) -> ActiveRun:
        async with self._guard:
            run = ActiveRun(session_id=session_id)
            self._runs[session_id] = run
            return run

    async def append(self, session_id: str, event: dict[str, Any]) -> None:
        run = self._runs.get(session_id)
        if run is None:
            return
        async with run.lock:
            run.events.append(event)
            if event.get("type") == "token":
                run.assistant_buffer += str((event.get("payload") or {}).get("text") or "")

    async def finish(self, session_id: str, status: str = "done") -> ActiveRun | None:
        run = self._runs.get(session_id)
        if run is None:
            return None
        async with run.lock:
            run.status = status
        return run

    async def get(self, session_id: str) -> ActiveRun | None:
        return self._runs.get(session_id)

    async def clear(self, session_id: str) -> None:
        async with self._guard:
            self._runs.pop(session_id, None)


active_runs = ActiveRunStore()
