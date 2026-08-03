"""Playwright browser channel for unauthenticated WeChat MP accounts."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from server.config import ROOT_DIR, get_settings

logger = logging.getLogger(__name__)

SESSION_PATH = ROOT_DIR / "data" / "wechat_session.json"
SHOT_DIR = ROOT_DIR / "data" / "logs" / "publish_shots"
MP_URL = "https://mp.weixin.qq.com/"


def session_valid() -> bool:
    return SESSION_PATH.exists() and SESSION_PATH.stat().st_size > 100


async def save_login_session(*, timeout_ms: int = 300_000) -> dict[str, Any]:
    """Open headed browser for QR login; persist storage_state."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        return {"ok": False, "error": "未安装 playwright，请运行 uv run playwright install chromium"}

    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(MP_URL)
        try:
            await page.wait_for_url("**/cgi-bin/home**", timeout=timeout_ms)
        except Exception:  # noqa: BLE001
            await browser.close()
            return {"ok": False, "error": "扫码登录超时，请重试"}
        await context.storage_state(path=str(SESSION_PATH))
        await browser.close()
    return {"ok": True, "path": str(SESSION_PATH)}


async def _screenshot(page: Any, run_id: str, step: str) -> str | None:
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOT_DIR / f"{run_id}_{step}.png"
        await page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("screenshot failed %s/%s: %s", run_id, step, exc)
        return None


async def publish_via_browser(
    *,
    run_id: str,
    title: str,
    author: str,
    digest: str,
    html: str,
    cover_path: Path,
) -> dict[str, Any]:
    """Paste rich HTML into MP editor and publish. Never raises — returns ok/error."""
    shots: list[str] = []
    if not session_valid():
        return {
            "ok": False,
            "error": "浏览器登录态失效，请到发布面板点「重新登录扫码」",
            "shots": shots,
        }
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return {"ok": False, "error": "未安装 playwright", "shots": shots}

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(storage_state=str(SESSION_PATH))
            page = await context.new_page()
            await page.goto(f"{MP_URL}cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1&type=10")
            await page.wait_for_timeout(2000)
            shot = await _screenshot(page, run_id, "open_editor")
            if shot:
                shots.append(shot)

            # Paste HTML via clipboard + CDP
            cdp = await page.context.new_cdp_session(page)
            await cdp.send(
                "Browser.setPermission",
                {"origin": MP_URL.rstrip("/"), "permission": {"name": "clipboard-read"}, "setting": "granted"},
            )
            await cdp.send(
                "Browser.setPermission",
                {"origin": MP_URL.rstrip("/"), "permission": {"name": "clipboard-write"}, "setting": "granted"},
            )
            await page.evaluate(
                """async (htmlContent) => {
                    const blob = new Blob([htmlContent], { type: 'text/html' });
                    const item = new ClipboardItem({ 'text/html': blob });
                    await navigator.clipboard.write([item]);
                }""",
                html,
            )
            editor = page.locator(".ProseMirror, #edui1_content, .editor-container").first
            await editor.click()
            await page.keyboard.press("Control+V")
            await page.wait_for_timeout(1500)

            await page.fill('input[name="title"], #title', title)
            author_sel = page.locator('input[name="author"], #author')
            if await author_sel.count():
                await author_sel.fill(author)
            digest_sel = page.locator('textarea[name="digest"], #digest')
            if await digest_sel.count():
                await digest_sel.fill(digest)

            # Cover upload
            file_input = page.locator('input[type="file"]').first
            if await file_input.count():
                await file_input.set_input_files(str(cover_path))
                await page.wait_for_timeout(2000)

            save_btn = page.get_by_text("保存", exact=False).first
            if await save_btn.count():
                await save_btn.click()
                await page.wait_for_timeout(2000)

            pub_btn = page.get_by_text("发表", exact=False).or_(page.get_by_text("发布", exact=False)).first
            if await pub_btn.count():
                await pub_btn.click()
                await page.wait_for_timeout(1000)
                confirm = page.get_by_text("确认发表", exact=False).or_(page.get_by_text("确定", exact=False)).first
                if await confirm.count():
                    await confirm.click()
                    await page.wait_for_timeout(3000)

            success = await page.get_by_text("发表成功", exact=False).or_(
                page.get_by_text("已发表", exact=False)
            ).count()
            if not success:
                shot = await _screenshot(page, run_id, "publish_failed")
                if shot:
                    shots.append(shot)
                await browser.close()
                return {
                    "ok": False,
                    "error": "浏览器发布未检测到成功提示（可能后台改版）",
                    "shots": shots,
                }
            await browser.close()
            return {"ok": True, "publish_mode": "browser", "shots": shots}
    except Exception as exc:  # noqa: BLE001
        logger.exception("browser publish failed run=%s", run_id)
        return {"ok": False, "error": f"浏览器发布异常：{exc}", "shots": shots}


def list_shots(run_id: str) -> list[str]:
    if not SHOT_DIR.exists():
        return []
    return sorted(str(p) for p in SHOT_DIR.glob(f"{run_id}_*.png"))
