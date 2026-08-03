"""Tests for browser publisher paste landing detection."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock

from server.publish.browser_publisher import (
    PASTE_MIN_LEN,
    PASTE_PROBE,
    paste_content_landed,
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


if __name__ == "__main__":
    unittest.main()
