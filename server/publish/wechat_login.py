"""Detached WeChat MP QR login subprocess control (start / status)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server.config import ROOT_DIR
from server.publish.browser_publisher import session_valid

logger = logging.getLogger(__name__)

LOGIN_STATUS_PATH = ROOT_DIR / "data" / "wechat_login.status.json"
LOGIN_LOG_PATH = ROOT_DIR / "data" / "logs" / "wechat_login.log"
LOGIN_SCRIPT = ROOT_DIR / "scripts" / "wechat_login.py"
PENDING_MAX_AGE_S = 300


def _parse_ts(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return None


def read_status_file() -> dict[str, Any]:
    if not LOGIN_STATUS_PATH.exists():
        return {"status": "idle", "ts": None, "detail": ""}
    try:
        raw = json.loads(LOGIN_STATUS_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("status payload must be object")
        return raw
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "ts": None, "detail": f"状态文件损坏：{exc}"}


def pending_active(*, now: float | None = None) -> bool:
    """True when status is pending and started within PENDING_MAX_AGE_S."""
    st = read_status_file()
    if st.get("status") != "pending":
        return False
    ts = _parse_ts(st.get("ts"))
    if ts is None:
        return True
    clock = now if now is not None else time.time()
    return (clock - ts) < PENDING_MAX_AGE_S


def resolve_login_state(*, now: float | None = None) -> str:
    st = read_status_file()
    status = str(st.get("status") or "idle")
    if status == "idle" and not LOGIN_STATUS_PATH.exists():
        return "idle"
    if status == "pending" and not pending_active(now=now):
        return "timeout"
    return status


def start_login_subprocess() -> dict[str, Any]:
    """Launch detached QR login script; never blocks on scan."""
    if pending_active():
        return {"ok": True, "already": True}

    if not LOGIN_SCRIPT.is_file():
        return {"ok": False, "error": f"登录脚本不存在：{LOGIN_SCRIPT}"}

    LOGIN_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log_f = open(LOGIN_LOG_PATH, "a", encoding="utf-8", buffering=1)

    popen_kwargs: dict[str, Any] = {
        "cwd": str(ROOT_DIR),
        "stdout": log_f,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        )
    else:
        popen_kwargs["start_new_session"] = True
        popen_kwargs["close_fds"] = True

    proc = subprocess.Popen([sys.executable, str(LOGIN_SCRIPT)], **popen_kwargs)
    logger.info("wechat login subprocess started pid=%s", proc.pid)
    return {"ok": True, "started": True, "pid": proc.pid}


def login_status_payload(*, now: float | None = None) -> dict[str, Any]:
    st = read_status_file()
    state = resolve_login_state(now=now)
    detail = str(st.get("detail") or "")
    if state == "timeout" and not detail:
        detail = "扫码超时（超过 5 分钟未完成）"
    return {
        "state": state,
        "detail": detail,
        "session_valid": session_valid(),
        "ts": st.get("ts"),
    }
