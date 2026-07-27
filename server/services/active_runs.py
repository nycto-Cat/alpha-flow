"""In-memory active run buffer for WS reconnect snapshots (M2)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any


# Sentinel delivered to subscriber queues when a run finishes.
_SUB_END = object()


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
        # Module-level runner registry — lives beyond a single WS connection.
        self.run_tasks: dict[str, asyncio.Task[Any]] = {}
        self.abort_events: dict[str, asyncio.Event] = {}
        self._subscribers: dict[str, list[asyncio.Queue[Any]]] = {}

    async def start(self, session_id: str) -> ActiveRun:
        async with self._guard:
            # End prior subscribers for this sid (new run replacing old buffer).
            for q in self._subscribers.pop(session_id, []):
                try:
                    q.put_nowait(_SUB_END)
                except asyncio.QueueFull:
                    pass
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
            subs = list(self._subscribers.get(session_id) or [])
        for q in subs:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def finish(self, session_id: str, status: str = "done") -> ActiveRun | None:
        run = self._runs.get(session_id)
        if run is None:
            return None
        async with run.lock:
            run.status = status
            subs = list(self._subscribers.pop(session_id, []))
        for q in subs:
            try:
                q.put_nowait(_SUB_END)
            except asyncio.QueueFull:
                pass
        self.abort_events.pop(session_id, None)
        return run

    async def get(self, session_id: str) -> ActiveRun | None:
        return self._runs.get(session_id)

    async def clear(self, session_id: str) -> None:
        async with self._guard:
            self._runs.pop(session_id, None)
            self.run_tasks.pop(session_id, None)
            self.abort_events.pop(session_id, None)
            for q in self._subscribers.pop(session_id, []):
                try:
                    q.put_nowait(_SUB_END)
                except asyncio.QueueFull:
                    pass

    async def subscribe(self, session_id: str) -> asyncio.Queue[Any]:
        """Register a queue that receives live events + end sentinel for this sid."""
        q: asyncio.Queue[Any] = asyncio.Queue(maxsize=2048)
        async with self._guard:
            self._subscribers.setdefault(session_id, []).append(q)
        return q

    async def snapshot_and_subscribe(
        self, session_id: str
    ) -> tuple[dict[str, Any] | None, asyncio.Queue[Any] | None]:
        """Atomic snapshot + subscribe so reconnect clients do not miss mid-flight events."""
        run = self._runs.get(session_id)
        if run is None:
            return None, None
        q: asyncio.Queue[Any] | None = None
        async with run.lock:
            active = {
                "status": run.status,
                "events": list(run.events),
                "assistant_buffer": run.assistant_buffer,
            }
            if run.status == "running":
                q = asyncio.Queue(maxsize=2048)
                self._subscribers.setdefault(session_id, []).append(q)
        return active, q

    async def unsubscribe(self, session_id: str, q: asyncio.Queue[Any]) -> None:
        async with self._guard:
            subs = self._subscribers.get(session_id)
            if not subs:
                return
            try:
                subs.remove(q)
            except ValueError:
                pass
            if not subs:
                self._subscribers.pop(session_id, None)

    @staticmethod
    def is_end_sentinel(item: Any) -> bool:
        return item is _SUB_END


active_runs = ActiveRunStore()
