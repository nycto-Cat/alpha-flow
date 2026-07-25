"""Process-global reference to the uvicorn / FastAPI main asyncio event loop.

Sync ToolHandlers (run via ``asyncio.to_thread(run_tool, ...)``) bridge async
work back with ``run_coroutine_threadsafe`` so shared asyncpg stays on the
loop that owns the pool. Calling ``fut.result()`` *on* the main-loop thread
would deadlock — always offload ``run_tool`` with ``to_thread`` first.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

_LOOP: asyncio.AbstractEventLoop | None = None


def set_main_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    global _LOOP
    _LOOP = loop


def get_main_loop() -> asyncio.AbstractEventLoop | None:
    return _LOOP


def run_coro_on_main(
    factory: Callable[[], Awaitable[T]],
    *,
    timeout: float = 120,
    label: str = "async",
) -> T:
    """Run ``factory()`` coroutine from a sync ToolHandler.

    - Main loop registered & running → ``run_coroutine_threadsafe`` (shared asyncpg OK).
    - Otherwise (CLI / unit tests) → ``asyncio.run`` on a temporary loop.
    """
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None

    main = get_main_loop()
    if running is not None and main is not None and running is main:
        raise RuntimeError(
            f"{label}: 禁止在主事件循环线程内联桥接（fut.result 会死锁）；"
            "请先 await asyncio.to_thread(run_tool, ...)"
        )

    if main is not None and main.is_running():
        fut = asyncio.run_coroutine_threadsafe(factory(), main)
        try:
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise RuntimeError(f"{label} 执行超时({timeout:.0f}s)") from None

    return asyncio.run(factory())
