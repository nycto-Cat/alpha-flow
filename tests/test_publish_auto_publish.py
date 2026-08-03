"""Tests for auto-publish toggle and draft-only publish paths."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from server.publish import publish_router
from server.publish.settings import resolve_auto_publish


class ApiDraftOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_draft_only_skips_submit_publish(self) -> None:
        cover = Path("cover.png")
        with patch(
            "server.publish.publish_router.wechat_mp.upload_cover_material",
            AsyncMock(return_value="thumb123"),
        ), patch(
            "server.publish.publish_router.wechat_mp.create_draft",
            AsyncMock(return_value="draft456"),
        ) as mock_draft, patch(
            "server.publish.publish_router.wechat_mp.submit_publish",
            AsyncMock(return_value="pub789"),
        ) as mock_submit, patch(
            "server.publish.publish_router.wechat_mp.poll_publish_status",
            AsyncMock(return_value={"publish_status": 0}),
        ) as mock_poll:
            result = await publish_router.publish_via_api(
                title="t",
                author="AlphaFlow",
                digest="d",
                html="<p>x</p>",
                cover_path=cover,
                draft_only=True,
            )

        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("draft_id"), "draft456")
        self.assertTrue(result.get("draft_only"))
        mock_draft.assert_awaited_once()
        mock_submit.assert_not_awaited()
        mock_poll.assert_not_awaited()


class BrowserDraftOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_draft_only_skips_publish_buttons(self) -> None:
        from server.publish import browser_publisher

        publish_queried = False

        save_btn = MagicMock()
        save_btn.count = AsyncMock(return_value=1)
        save_btn.click = AsyncMock()
        save_btn.first = save_btn

        author_sel = MagicMock()
        author_sel.count = AsyncMock(return_value=0)
        digest_sel = MagicMock()
        digest_sel.count = AsyncMock(return_value=0)
        file_input = MagicMock()
        file_input.count = AsyncMock(return_value=0)

        def get_by_text(text: str, **kw: object) -> MagicMock:
            nonlocal publish_queried
            if "发表" in text or "发布" in text:
                publish_queried = True
                btn = MagicMock()
                btn.count = AsyncMock(return_value=1)
                btn.click = AsyncMock()
                btn.or_ = MagicMock(return_value=btn)
                btn.first = MagicMock(return_value=btn)
                return btn
            if "保存" in text:
                return save_btn

        def make_locator(*, count: int = 0, with_first: bool = False) -> MagicMock:
            loc = MagicMock()
            loc.count = AsyncMock(return_value=count)
            loc.fill = AsyncMock()
            loc.click = AsyncMock()
            if with_first:
                first = MagicMock()
                first.count = AsyncMock(return_value=1)
                first.fill = AsyncMock()
                first.click = AsyncMock()
                first.set_input_files = AsyncMock()
                first.inner_text = AsyncMock(return_value="本文由 AI 生成" + "x" * 300)
                loc.first = first
            return loc

        page = MagicMock()
        page.url = "https://mp.weixin.qq.com/cgi-bin/appmsg"
        page.goto = AsyncMock()
        page.wait_for_timeout = AsyncMock()
        page.fill = AsyncMock()
        page.query_selector = AsyncMock(return_value=None)
        page.get_by_text = MagicMock(side_effect=get_by_text)
        page.locator = MagicMock(return_value=make_locator(with_first=True))
        page.frames = []
        page.frame = MagicMock(return_value=None)
        page.evaluate = AsyncMock(return_value="1234567890")

        editor = MagicMock()
        editor.click = AsyncMock()
        editor.evaluate = AsyncMock()
        editor.inner_text = AsyncMock(return_value="本文由 AI 生成" + "x" * 300)

        browser = MagicMock()
        context = MagicMock()
        context.new_page = AsyncMock(return_value=page)
        context.add_init_script = AsyncMock()
        context.close = AsyncMock()
        browser.new_context = AsyncMock(return_value=context)
        browser.close = AsyncMock()

        playwright = MagicMock()
        playwright.chromium.launch = AsyncMock(return_value=browser)
        playwright_cm = MagicMock()
        playwright_cm.__aenter__ = AsyncMock(return_value=playwright)
        playwright_cm.__aexit__ = AsyncMock(return_value=False)

        with patch.object(browser_publisher, "session_valid", return_value=True), patch(
            "playwright.async_api.async_playwright",
            return_value=playwright_cm,
            create=True,
        ), patch(
            "server.config.get_settings",
            return_value=MagicMock(wechat_browser_headed=False),
        ), patch.object(
            browser_publisher,
            "_session_expired_on_page",
            AsyncMock(return_value=False),
        ), patch.object(
            browser_publisher,
            "_find_editor",
            AsyncMock(return_value=editor),
        ), patch.object(
            browser_publisher,
            "_paste_html_into_editor",
            AsyncMock(return_value=True),
        ), patch.object(
            browser_publisher,
            "_click_save_draft",
            AsyncMock(return_value=True),
        ), patch.object(
            browser_publisher,
            "_draft_saved",
            AsyncMock(return_value=True),
        ), patch.object(
            browser_publisher,
            "_screenshot",
            AsyncMock(return_value="/tmp/draft_saved.png"),
        ):
            result = await browser_publisher.publish_via_browser(
                run_id="run-draft",
                title="t",
                author="AlphaFlow",
                digest="d",
                html="<p>x</p>",
                cover_path=Path("cover.png"),
                draft_only=True,
            )

        self.assertTrue(result.get("ok"))
        self.assertTrue(result.get("draft_only"))
        self.assertFalse(publish_queried)


class AutoPublishPriorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_web_overrides_env(self) -> None:
        with patch.dict(os.environ, {"WECHAT_AUTO_PUBLISH": "true"}, clear=False), patch(
            "server.publish.settings.get_setting",
            AsyncMock(return_value={"value": {"auto_publish": False}}),
        ):
            auto, source = await resolve_auto_publish()
        self.assertFalse(auto)
        self.assertEqual(source, "web")

    async def test_env_when_web_unset(self) -> None:
        with patch.dict(os.environ, {"WECHAT_AUTO_PUBLISH": "true"}, clear=False), patch(
            "server.publish.settings.get_setting",
            AsyncMock(return_value=None),
        ):
            auto, source = await resolve_auto_publish()
        self.assertTrue(auto)
        self.assertEqual(source, "env")

    async def test_default_off_when_unset(self) -> None:
        env = os.environ.copy()
        env.pop("WECHAT_AUTO_PUBLISH", None)
        with patch.dict(os.environ, env, clear=True), patch(
            "server.publish.settings.get_setting",
            AsyncMock(return_value=None),
        ):
            auto, source = await resolve_auto_publish()
        self.assertFalse(auto)
        self.assertEqual(source, "default")


if __name__ == "__main__":
    unittest.main()
