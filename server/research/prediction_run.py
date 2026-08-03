"""T+1 生成互斥：手动触发与 19:00 调度共用一把锁。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from server.core.freshness_policy import format_cn_datetime

_PRED_RUN_LOCK = asyncio.Lock()
_PRED_RUN_STATE: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "trigger": None,
    "last_ok": None,
    "last_message": None,
}


class PredictionRunConflict(Exception):
    """已有生成在进行。"""


def prediction_run_status() -> dict[str, Any]:
    s = dict(_PRED_RUN_STATE)
    for k in ("started_at", "finished_at"):
        val = s.get(k)
        if isinstance(val, datetime):
            s[k] = format_cn_datetime(val)
    return s


def _trigger_label(trigger: str | None) -> str:
    if trigger == "manual":
        return "手动"
    if trigger == "scheduler":
        return "定时任务"
    return str(trigger or "—")


def prediction_run_note(*, ok: bool | None = None, message: str | None = None) -> None:
    if ok is not None:
        _PRED_RUN_STATE["last_ok"] = ok
    if message is not None:
        _PRED_RUN_STATE["last_message"] = message[:500]


@asynccontextmanager
async def prediction_run_guard(trigger: str) -> AsyncIterator[None]:
    if _PRED_RUN_LOCK.locked():
        started = _PRED_RUN_STATE.get("started_at")
        started_cn = format_cn_datetime(started) if isinstance(started, datetime) else str(started or "—")
        raise PredictionRunConflict(
            f"T+1 预测正在生成中（{_trigger_label(_PRED_RUN_STATE.get('trigger'))} 于 {started_cn} 触发）"
        )
    async with _PRED_RUN_LOCK:
        _PRED_RUN_STATE.update(
            running=True,
            started_at=datetime.now(timezone.utc),
            trigger=trigger,
            last_ok=None,
            last_message=None,
            finished_at=None,
        )
        try:
            yield
            if _PRED_RUN_STATE.get("last_ok") is None:
                _PRED_RUN_STATE.update(last_ok=True, last_message="ok")
        except Exception as exc:
            _PRED_RUN_STATE.update(last_ok=False, last_message=str(exc)[:500])
            raise
        finally:
            _PRED_RUN_STATE.update(
                running=False,
                finished_at=datetime.now(timezone.utc),
            )
