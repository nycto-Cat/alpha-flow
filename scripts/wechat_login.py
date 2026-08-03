#!/usr/bin/env python3
"""Detached WeChat MP QR login (headed Chromium, sync Playwright).

Stdout/stderr are redirected by the parent process to data/logs/wechat_login.log.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.publish.browser_publisher import (  # noqa: E402
    ANTI_DETECT_INIT_SCRIPT,
    ANTI_DETECT_LAUNCH_ARGS,
    CHROME_UA,
    MP_URL,
    SESSION_PATH,
    STEALTH_CONTEXT_OPTIONS,
)
from server.publish.wechat_login import LOGIN_STATUS_PATH  # noqa: E402

WAIT_TIMEOUT_MS = 300_000
NO_DESKTOP_MSG = "无交互桌面环境，请从终端交互式启动服务后扫码"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_status(status: str, *, detail: str = "") -> None:
    LOGIN_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, str] = {"status": status, "ts": _now_iso()}
    if detail:
        payload["detail"] = detail
    LOGIN_STATUS_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _traceback_tail(exc: BaseException | None = None) -> str:
    if exc is not None:
        lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    else:
        lines = traceback.format_exc().splitlines(keepends=True)
        lines = [line if line.endswith("\n") else line + "\n" for line in lines]
    tail = "".join(lines).strip().splitlines()
    return "\n".join(tail[-5:])


def _has_interactive_desktop() -> bool:
    if sys.platform == "win32":
        session = (os.environ.get("SESSIONNAME") or "").upper()
        if session in ("", "SERVICES"):
            return False
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def main() -> int:
    if not _has_interactive_desktop():
        _write_status("error", detail=NO_DESKTOP_MSG)
        return 1

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        _write_status(
            "error",
            detail="未安装 playwright，请运行 uv run playwright install chromium",
        )
        return 1

    _write_status("pending")
    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=False,
                args=ANTI_DETECT_LAUNCH_ARGS,
            )
            context = browser.new_context(**STEALTH_CONTEXT_OPTIONS)
            context.add_init_script(ANTI_DETECT_INIT_SCRIPT)
            page = context.new_page()
            page.goto(MP_URL)
            try:
                page.wait_for_url("**/cgi-bin/home**", timeout=WAIT_TIMEOUT_MS)
            except Exception as exc:  # noqa: BLE001
                browser.close()
                _write_status("timeout", detail=_traceback_tail(exc))
                return 1
            try:
                uin = page.evaluate("() => (window.wx && String(window.wx.uin)) || '0'")
            except Exception:  # noqa: BLE001
                uin = "0"
            if uin in ("", "0"):
                browser.close()
                _write_status("error", detail="扫码后仍未获取登录态（uin=0），请重试")
                return 1
            context.storage_state(path=str(SESSION_PATH))
            browser.close()
        uin_suffix = uin[-4:] if len(uin) >= 4 else uin
        _write_status("success", detail=f"uin 尾号 {uin_suffix}")
        return 0
    except Exception as exc:  # noqa: BLE001
        _write_status("error", detail=_traceback_tail(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
