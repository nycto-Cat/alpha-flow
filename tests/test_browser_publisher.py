"""Tests for browser publisher paste landing detection and editor discovery."""

from __future__ import annotations

import logging
import unittest
import unittest.mock
from unittest.mock import AsyncMock, MagicMock

from server.publish.browser_publisher import (
    PASTE_MIN_LEN,
    PASTE_PROBE,
    _dom_outline,
    _dump_page_html,
    _fail,
    _find_editor,
    _log_publish_fingerprint,
    _probe_editor_once,
    _session_expired_on_page,
    new_stealth_context,
    paste_content_landed,
    publish_launch_args,
    _paste_landed,
)


class PasteContentLandedTests(unittest.TestCase):
    def test_probe_text_passes(self) -> None:
        self.assertTrue(paste_content_landed(f"卷首标识：{PASTE_PROBE}，内容为量化实验记录"))

    def test_long_content_passes_without_probe(self) -> None:
        body = "x" * PASTE_MIN_LEN
        self.assertTrue(paste_content_landed(body))
        self.assertNotIn(PASTE_PROBE, body)

    def test_short_without_probe_fails(self) -> None:
        self.assertFalse(paste_content_landed("短正文"))
        self.assertFalse(paste_content_landed(None))
        self.assertFalse(paste_content_landed("   "))

    def test_threshold_boundary(self) -> None:
        self.assertFalse(paste_content_landed("a" * (PASTE_MIN_LEN - 1)))
        self.assertTrue(paste_content_landed("a" * PASTE_MIN_LEN))


class PasteLandedAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_paste_landed_delegates_to_inner_text(self) -> None:
        editor = MagicMock()
        editor.inner_text = AsyncMock(
            return_value=f"本文由 {PASTE_PROBE}，内容为量化系统信号实验记录"
        )
        self.assertTrue(await _paste_landed(editor))

    async def test_paste_landed_editor_error_returns_false(self) -> None:
        editor = MagicMock()
        editor.inner_text = AsyncMock(side_effect=RuntimeError("no editor"))
        self.assertFalse(await _paste_landed(editor))


class FindEditorTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_editor_once_in_ueditor_frame_body(self) -> None:
        body = MagicMock()
        body.is_visible = AsyncMock(return_value=True)
        frame = MagicMock()
        frame.name = "ueditor_0"
        frame.url = "about:blank"
        frame.query_selector = AsyncMock(return_value=body)

        page = MagicMock()
        page.frame = MagicMock(return_value=frame)
        page.frames = [frame]

        found = await _probe_editor_once(page)
        self.assertIs(found, body)

    async def test_find_editor_in_ueditor_frame_body(self) -> None:
        body = MagicMock()
        body.is_visible = AsyncMock(return_value=True)
        frame = MagicMock()
        frame.name = "ueditor_0"
        frame.url = "about:blank"
        frame.query_selector = AsyncMock(return_value=body)

        page = MagicMock()
        page.frame = MagicMock(return_value=frame)
        page.frames = [frame]

        found = await _find_editor(page)
        self.assertIs(found, body)
        page.wait_for_timeout.assert_not_called()

    async def test_find_editor_falls_back_to_contenteditable(self) -> None:
        editor = MagicMock()
        editor.is_visible = AsyncMock(return_value=True)
        frame = MagicMock()
        frame.name = ""
        frame.url = "https://mp.weixin.qq.com/"
        frame.query_selector = AsyncMock(
            side_effect=lambda sel: editor if sel == "[contenteditable='true']" else None
        )

        page = MagicMock()
        page.frame = MagicMock(return_value=None)
        page.frames = [frame]
        page.wait_for_timeout = AsyncMock()

        found = await _find_editor(page)
        self.assertIs(found, editor)
        page.wait_for_timeout.assert_not_called()

    async def test_find_editor_polls_until_found(self) -> None:
        editor = MagicMock()
        editor.is_visible = AsyncMock(return_value=True)
        calls = {"n": 0}

        async def probe_side_effect(_page: MagicMock) -> MagicMock | None:
            calls["n"] += 1
            return editor if calls["n"] >= 2 else None

        page = MagicMock()
        page.wait_for_timeout = AsyncMock()

        with unittest.mock.patch(
            "server.publish.browser_publisher._probe_editor_once",
            side_effect=probe_side_effect,
        ):
            found = await _find_editor(page, timeout_ms=5_000)

        self.assertIs(found, editor)
        page.wait_for_timeout.assert_awaited_once()

    async def test_find_editor_returns_none_when_missing(self) -> None:
        frame = MagicMock()
        frame.name = ""
        frame.url = "https://mp.weixin.qq.com/"
        frame.query_selector = AsyncMock(return_value=None)

        page = MagicMock()
        page.frame = MagicMock(return_value=None)
        page.frames = [frame]
        page.wait_for_timeout = AsyncMock()

        self.assertIsNone(await _find_editor(page, timeout_ms=0))
        page.wait_for_timeout.assert_not_called()


class DomOutlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_dom_outline_lists_frames_and_counts(self) -> None:
        node = MagicMock()
        frame = MagicMock()
        frame.name = "ueditor_0"
        frame.url = "https://mp.weixin.qq.com/ueditor"
        frame.query_selector_all = AsyncMock(return_value=[node, node])

        page = MagicMock()
        page.url = "https://mp.weixin.qq.com/cgi-bin/appmsg"
        page.frames = [frame]

        outline = await _dom_outline(page)
        self.assertIn("frames=1", outline)
        self.assertIn("frame name='ueditor_0'", outline)
        self.assertIn("[contenteditable] × 2", outline)


class StealthLaunchTests(unittest.TestCase):
    def test_headless_launch_args(self) -> None:
        headless, args = publish_launch_args(headed=False)
        self.assertTrue(headless)
        self.assertIn("--disable-blink-features=AutomationControlled", args)
        self.assertNotIn("--window-position=-2400,0", args)

    def test_headed_offscreen_launch_args(self) -> None:
        headless, args = publish_launch_args(headed=True)
        self.assertFalse(headless)
        self.assertIn("--window-position=-2400,0", args)


class StealthContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_stealth_context_applies_init_script(self) -> None:
        browser = MagicMock()
        context = MagicMock()
        context.add_init_script = AsyncMock()
        browser.new_context = AsyncMock(return_value=context)

        ctx = await new_stealth_context(browser, storage_state="/tmp/session.json")

        self.assertIs(ctx, context)
        browser.new_context.assert_awaited_once()
        kwargs = browser.new_context.await_args.kwargs
        self.assertEqual(kwargs.get("locale"), "zh-CN")
        self.assertEqual(kwargs.get("storage_state"), "/tmp/session.json")
        context.add_init_script.assert_awaited_once()


class FingerprintLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_log_publish_fingerprint(self) -> None:
        page = MagicMock()
        page.evaluate = AsyncMock(
            side_effect=[
                "Mozilla/5.0 Chrome/126.0.0.0 Safari/537.36",
                "undefined",
            ]
        )
        with self.assertLogs("server.publish.browser_publisher", level="INFO") as captured:
            await _log_publish_fingerprint(page, "1234567890")
        joined = "\n".join(captured.output)
        self.assertIn("publish browser fingerprint", joined)
        self.assertNotIn("HeadlessChrome", joined)
        self.assertIn("undefined", joined)
        self.assertIn("7890", joined)


class SessionExpiredTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_expired_when_login_in_url(self) -> None:
        page = MagicMock()
        page.url = "https://mp.weixin.qq.com/cgi-bin/login"
        self.assertTrue(await _session_expired_on_page(page))

    async def test_session_expired_when_uin_zero(self) -> None:
        page = MagicMock()
        page.url = "https://mp.weixin.qq.com/cgi-bin/appmsg"
        page.evaluate = AsyncMock(return_value="0")
        indicator = MagicMock()
        indicator.count = AsyncMock(return_value=0)
        indicator.or_ = MagicMock(return_value=indicator)
        page.get_by_text = MagicMock(return_value=indicator)
        self.assertTrue(await _session_expired_on_page(page))

    async def test_session_expired_when_qr_prompt_visible(self) -> None:
        indicator = MagicMock()
        indicator.count = AsyncMock(return_value=1)
        indicator.or_ = MagicMock(return_value=indicator)
        page = MagicMock()
        page.url = "https://mp.weixin.qq.com/"
        page.get_by_text = MagicMock(return_value=indicator)
        self.assertTrue(await _session_expired_on_page(page))


class FailLoggingTests(unittest.TestCase):
    def test_fail_logs_error(self) -> None:
        with self.assertLogs("server.publish.browser_publisher", level="ERROR") as captured:
            result = _fail("run1", "find_editor", "missing editor", [])
        self.assertFalse(result["ok"])
        self.assertTrue(any("browser publish failed" in msg for msg in captured.output))


class DumpPageHtmlTests(unittest.IsolatedAsyncioTestCase):
    async def test_dump_page_html_writes_snapshot(self) -> None:
        import tempfile
        from pathlib import Path

        page = MagicMock()
        page.content = AsyncMock(return_value="<html><body>editor shell</body></html>")

        with tempfile.TemporaryDirectory() as tmp:
            shot_dir = Path(tmp)
            with unittest.mock.patch("server.publish.browser_publisher.SHOT_DIR", shot_dir):
                head, saved = await _dump_page_html(page, "run-html")

            self.assertIn("editor shell", head)
            self.assertIsNotNone(saved)
            snapshot = shot_dir / "run-html_editor_not_found.html"
            self.assertTrue(snapshot.exists())
            self.assertIn("editor shell", snapshot.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
