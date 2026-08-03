"""Playwright browser channel for unauthenticated WeChat MP accounts."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from server.config import ROOT_DIR

logger = logging.getLogger(__name__)

SESSION_PATH = ROOT_DIR / "data" / "wechat_session.json"
SHOT_DIR = ROOT_DIR / "data" / "logs" / "publish_shots"
MP_URL = "https://mp.weixin.qq.com/"

PASTE_PROBE = "AI 生成"
PASTE_MIN_LEN = 200
SESSION_EXPIRY_MARGIN_S = 12 * 3600

EDITOR_SELECTORS = (
    ".ProseMirror",
    "#edui1_content",
    ".editor-container",
    ".edui-body-container",
    "[contenteditable='true']",
)
SAVE_DRAFT_LABELS = ("保存为草稿", "保存草稿", "保存")

MP_AUTH_COOKIES = frozenset({
    "slave_sid",
    "slave_user",
    "bizuin",
    "data_bizuin",
    "data_ticket",
    "appmsg_token",
})

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

ANTI_DETECT_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled"]

HEADED_OFFSCREEN_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--window-position=-2400,0",
]

ANTI_DETECT_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh'] });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3] });
window.chrome = window.chrome || { runtime: {} };
"""

STEALTH_CONTEXT_OPTIONS: dict[str, Any] = {
    "user_agent": CHROME_UA,
    "locale": "zh-CN",
    "viewport": {"width": 1920, "height": 1080},
}


def publish_launch_args(*, headed: bool) -> tuple[bool, list[str]]:
    """Return (headless, chromium args) for publish/login browsers."""
    if headed:
        return False, list(HEADED_OFFSCREEN_ARGS)
    return True, list(ANTI_DETECT_LAUNCH_ARGS)


async def launch_chromium(playwright: Any, *, headed: bool) -> Any:
    """Launch Chromium with anti-automation flags; prefer full channel when available."""
    headless, args = publish_launch_args(headed=headed)
    try:
        return await playwright.chromium.launch(
            headless=headless,
            channel="chromium",
            args=args,
        )
    except Exception:  # noqa: BLE001
        return await playwright.chromium.launch(
            headless=headless,
            args=args,
        )


async def new_stealth_context(browser: Any, *, storage_state: str | None = None) -> Any:
    kwargs = dict(STEALTH_CONTEXT_OPTIONS)
    if storage_state:
        kwargs["storage_state"] = storage_state
    context = await browser.new_context(**kwargs)
    await context.add_init_script(ANTI_DETECT_INIT_SCRIPT)
    return context


def session_valid() -> bool:
    """存在至少一枚未过期的公众号【认证】cookie（统计 cookie 不算，留 12h 余量）。"""
    try:
        data = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    now = time.time()
    for ck in data.get("cookies") or []:
        name = str(ck.get("name") or "")
        if name not in MP_AUTH_COOKIES:
            continue
        exp_raw = ck.get("expires", -1)
        try:
            exp = float(exp_raw if exp_raw is not None else -1)
        except (TypeError, ValueError):
            continue
        if exp == -1 or exp > now + SESSION_EXPIRY_MARGIN_S:
            return True
    return False


def _fail(
    run_id: str,
    step: str,
    error: str,
    shots: list[str],
    *,
    failed_stage: str = "draft",
) -> dict[str, Any]:
    logger.error(
        "browser publish failed: run_id=%s step=%s error=%s shots=%s",
        run_id,
        step,
        error[:500],
        shots,
    )
    return {"ok": False, "error": error, "shots": shots, "failed_stage": failed_stage}


async def _probe_editor_once(page: Any) -> Any | None:
    """Single cross-frame editor probe (no waiting)."""
    try:
        frame = page.frame(name="ueditor_0") or next(
            (f for f in page.frames if "ueditor" in (f.name or "")),
            None,
        )
        if frame:
            body = await frame.query_selector("body")
            if body and await body.is_visible():
                return body
    except Exception:  # noqa: BLE001
        pass

    for frame in page.frames:
        for sel in EDITOR_SELECTORS:
            try:
                el = await frame.query_selector(sel)
                if el and await el.is_visible():
                    return el
            except Exception:  # noqa: BLE001
                continue
    return None


async def _find_editor(page: Any, *, timeout_ms: int = 30_000) -> Any | None:
    """Cross-frame editor discovery; poll until SPA renders or timeout."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        found = await _probe_editor_once(page)
        if found is not None:
            return found
        if time.monotonic() >= deadline:
            return None
        await page.wait_for_timeout(1_000)


async def _dom_outline(page: Any) -> str:
    """List frames and editor candidates for diagnostics."""
    lines = [f"url={page.url}", f"frames={len(page.frames)}"]
    for frame in page.frames:
        frame_url = (frame.url or "")[:80]
        lines.append(f"  frame name={frame.name!r} url={frame_url}")
        for sel in ("[contenteditable]", "iframe", ".ProseMirror", ".edui-body-container"):
            try:
                nodes = await frame.query_selector_all(sel)
                if nodes:
                    lines.append(f"    {sel} × {len(nodes)}")
            except Exception:  # noqa: BLE001
                pass
    return "\n".join(lines)


async def _dump_page_html(page: Any, run_id: str) -> tuple[str, str | None]:
    """Return page HTML head (4000 chars) and optional full snapshot path."""
    try:
        full_html = await page.content()
    except Exception:  # noqa: BLE001
        return "<page.content() 失败>", None
    snapshot_path = SHOT_DIR / f"{run_id}_editor_not_found.html"
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        snapshot_path.write_text(full_html, encoding="utf-8")
        return full_html[:4000], str(snapshot_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("html snapshot write failed run=%s: %s", run_id, exc)
        return full_html[:4000], None


async def _read_page_uin(page: Any) -> str:
    try:
        return await page.evaluate("() => (window.wx && String(window.wx.uin)) || '0'")
    except Exception:  # noqa: BLE001
        return "0"


async def _log_publish_fingerprint(page: Any, uin: str) -> None:
    try:
        ua = await page.evaluate("() => navigator.userAgent")
        webdriver = await page.evaluate("() => String(navigator.webdriver)")
    except Exception:  # noqa: BLE001
        ua, webdriver = "?", "?"
    uin_disp = uin[-4:] if uin not in ("", "0") else uin
    logger.info(
        "publish browser fingerprint: ua=%s webdriver=%s uin=%s",
        ua,
        webdriver,
        uin_disp,
    )


async def _session_expired_on_page(page: Any, *, uin: str | None = None) -> bool:
    url = (page.url or "").lower()
    if "login" in url:
        return True
    if uin is None:
        uin = await _read_page_uin(page)
    if uin in ("", "0"):
        return True
    try:
        indicators = page.get_by_text("扫码", exact=False).or_(
            page.get_by_text("请使用微信扫码", exact=False)
        )
        return await indicators.count() > 0
    except Exception:  # noqa: BLE001
        return False


async def _fill_first_visible(page: Any, selectors: tuple[str, ...], value: str) -> bool:
    for sel in selectors:
        try:
            el = await page.query_selector(sel)
            if el and await el.is_visible():
                await el.fill(value)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def _click_save_draft(page: Any) -> bool:
    for label in SAVE_DRAFT_LABELS:
        try:
            btn = page.get_by_text(label, exact=False).first
            if await btn.count():
                await btn.click()
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


async def _screenshot(page: Any, run_id: str, step: str) -> str | None:
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOT_DIR / f"{run_id}_{step}.png"
        await page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("screenshot failed %s/%s: %s", run_id, step, exc)
        return None


def paste_content_landed(content: str | None) -> bool:
    """True when editor body shows the commentary probe or enough text."""
    text = (content or "").strip()
    return (PASTE_PROBE in (content or "")) or len(text) >= PASTE_MIN_LEN


async def _paste_landed(editor: Any) -> bool:
    try:
        content = await editor.inner_text()
        return paste_content_landed(content)
    except Exception:  # noqa: BLE001
        return False


async def _grant_clipboard_browser_cdp(browser: Any) -> None:
    """Best-effort browser-level clipboard permission (level-3 fallback only)."""
    browser_cdp = await browser.new_browser_cdp_session()
    for perm in ("clipboard-read", "clipboard-write"):
        try:
            await browser_cdp.send(
                "Browser.setPermission",
                {"permission": {"name": perm}, "setting": "granted"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Browser.setPermission %s failed: %s", perm, exc)


async def _paste_html_into_editor(
    *,
    page: Any,
    browser: Any,
    editor: Any,
    html: str,
    run_id: str,
    shots: list[str],
) -> bool:
    """Three-level paste: synthetic ClipboardEvent → execCommand → real clipboard."""
    await editor.click()
    await page.wait_for_timeout(300)

    await editor.evaluate(
        """(node, htmlContent) => {
            node.focus();
            const dt = new DataTransfer();
            dt.setData('text/html', htmlContent);
            const div = document.createElement('div');
            div.innerHTML = htmlContent;
            dt.setData('text/plain', div.innerText);
            node.dispatchEvent(new ClipboardEvent('paste', {
                clipboardData: dt, bubbles: true, cancelable: true,
            }));
        }""",
        html,
    )
    await page.wait_for_timeout(1500)

    if await _paste_landed(editor):
        logger.info("browser paste lv1 synthetic ClipboardEvent succeeded run=%s", run_id)
        return True

    shot = await _screenshot(page, run_id, "paste_lv1_failed")
    if shot:
        shots.append(shot)
    logger.info("browser paste lv1 failed, trying execCommand run=%s", run_id)

    await editor.click()
    await editor.evaluate(
        """(node, htmlContent) => {
            node.focus();
            document.execCommand('insertHTML', false, htmlContent);
        }""",
        html,
    )
    await page.wait_for_timeout(1500)

    if await _paste_landed(editor):
        logger.info("browser paste lv2 execCommand insertHTML succeeded run=%s", run_id)
        return True

    shot = await _screenshot(page, run_id, "paste_lv2_failed")
    if shot:
        shots.append(shot)
    logger.info("browser paste lv2 failed, trying real clipboard run=%s", run_id)

    try:
        await _grant_clipboard_browser_cdp(browser)
    except Exception as exc:  # noqa: BLE001
        logger.warning("browser paste lv3 CDP permission grant failed run=%s: %s", run_id, exc)

    await editor.click()
    try:
        await page.evaluate(
            """async (htmlContent) => {
                const blob = new Blob([htmlContent], { type: 'text/html' });
                await navigator.clipboard.write([
                    new ClipboardItem({ 'text/html': blob })
                ]);
            }""",
            html,
        )
        await page.keyboard.press("Control+V")
        await page.wait_for_timeout(1500)
    except Exception as exc:  # noqa: BLE001
        logger.warning("browser paste lv3 clipboard.write failed run=%s: %s", run_id, exc)

    if await _paste_landed(editor):
        logger.info("browser paste lv3 real clipboard succeeded run=%s", run_id)
        return True

    shot = await _screenshot(page, run_id, "paste_all_failed")
    if shot:
        shots.append(shot)
    return False


async def _draft_saved(page: Any) -> bool:
    """Detect WeChat MP draft save success in editor."""
    try:
        indicators = page.get_by_text("保存成功", exact=False).or_(
            page.get_by_text("已保存", exact=False)
        ).or_(page.get_by_text("保存草稿成功", exact=False))
        return await indicators.count() > 0
    except Exception:  # noqa: BLE001
        return False


async def publish_via_browser(
    *,
    run_id: str,
    title: str,
    author: str,
    digest: str,
    html: str,
    cover_path: Path,
    draft_only: bool = False,
) -> dict[str, Any]:
    """Paste rich HTML into MP editor and publish. Never raises — returns ok/error."""
    shots: list[str] = []
    if not session_valid():
        return _fail(
            run_id,
            "session_expired",
            "浏览器登录态失效，请到发布面板点「重新登录扫码」",
            shots,
            failed_stage="connect",
        )
    try:
        from playwright.async_api import async_playwright

        from server.config import get_settings
    except ImportError:
        return _fail(run_id, "playwright_missing", "未安装 playwright", shots)

    try:
        settings = get_settings()
        headed = settings.wechat_browser_headed
        logger.info(
            "publish_via_browser start run_id=%s headed=%s draft_only=%s session_valid=true",
            run_id,
            headed,
            draft_only,
        )
        async with async_playwright() as p:
            browser = await launch_chromium(p, headed=settings.wechat_browser_headed)
            context = await new_stealth_context(browser, storage_state=str(SESSION_PATH))
            page = await context.new_page()
            await page.goto(f"{MP_URL}cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1&type=10")
            try:
                await page.wait_for_load_state("networkidle", timeout=15_000)
            except Exception:  # noqa: BLE001
                pass

            uin = await _read_page_uin(page)
            await _log_publish_fingerprint(page, uin)
            if await _session_expired_on_page(page, uin=uin):
                shot = await _screenshot(page, run_id, "session_expired")
                if shot:
                    shots.append(shot)
                await browser.close()
                return _fail(
                    run_id,
                    "session_expired",
                    "登录态已被服务端吊销（uin=0 或跳转登录页），请到发布面板点「重新登录扫码」",
                    shots,
                    failed_stage="connect",
                )

            shot = await _screenshot(page, run_id, "open_editor")
            if shot:
                shots.append(shot)

            editor = await _find_editor(page)
            if editor is None:
                outline = await _dom_outline(page)
                body_html, html_path = await _dump_page_html(page, run_id)
                shot = await _screenshot(page, run_id, "editor_not_found")
                if shot:
                    shots.append(shot)
                html_note = f"\n--- full html ---\n{html_path}" if html_path else ""
                await browser.close()
                return _fail(
                    run_id,
                    "find_editor",
                    "未找到正文编辑器（等待 30s 后仍无候选元素）："
                    f"\n{outline}\n--- page html head ---\n{body_html}{html_note}",
                    shots,
                )

            pasted = await _paste_html_into_editor(
                page=page,
                browser=browser,
                editor=editor,
                html=html,
                run_id=run_id,
                shots=shots,
            )
            if not pasted:
                await browser.close()
                return _fail(
                    run_id,
                    "paste_failed",
                    "三级粘贴均未生效（编辑器选择器可能已改版，请查看截图）",
                    shots,
                )

            await _fill_first_visible(
                page,
                ('input[placeholder*="标题"]', 'input[name="title"]', "#title"),
                title,
            )
            await _fill_first_visible(
                page,
                ('input[placeholder*="作者"]', 'input[name="author"]', "#author"),
                author,
            )
            await _fill_first_visible(
                page,
                ('textarea[placeholder*="摘要"]', 'textarea[name="digest"]', "#digest"),
                digest,
            )

            file_input = page.locator('input[type="file"]').first
            if await file_input.count():
                await file_input.set_input_files(str(cover_path))
                await page.wait_for_timeout(2000)

            if not await _click_save_draft(page):
                await browser.close()
                return _fail(
                    run_id,
                    "save_draft_button",
                    "未找到保存草稿按钮",
                    shots,
                )
            await page.wait_for_timeout(2000)

            draft_saved = await _draft_saved(page)
            shot = await _screenshot(page, run_id, "draft_saved")
            if shot:
                shots.append(shot)

            if draft_only:
                await browser.close()
                if not draft_saved:
                    return _fail(
                        run_id,
                        "draft_not_saved",
                        "草稿保存未检测到成功提示（请查看 draft_saved 截图）",
                        shots,
                    )
                return {
                    "ok": True,
                    "publish_mode": "browser",
                    "draft_only": True,
                    "shots": shots,
                }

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
                return _fail(
                    run_id,
                    "publish_failed",
                    "浏览器发布未检测到成功提示（可能后台改版）",
                    shots,
                    failed_stage="publish",
                )
            await browser.close()
            return {"ok": True, "publish_mode": "browser", "shots": shots}
    except Exception as exc:  # noqa: BLE001
        logger.exception("browser publish failed run=%s", run_id)
        return _fail(run_id, "exception", f"浏览器发布异常：{exc}", shots)


def list_shots(run_id: str) -> list[str]:
    if not SHOT_DIR.exists():
        return []
    return sorted(str(p) for p in SHOT_DIR.glob(f"{run_id}_*.png"))
