"""Tests for CONSULT_ENABLED / CONSULT_TOP_N env + trading.auto merge."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from server.trading.consult_settings import (
    clamp_consult_top_n,
    disabled_consult_payload,
    resolve_consult_config,
)


class ConsultConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_env_disabled_skips_consult(self) -> None:
        cfg = {"consult_enabled": True, "consult_top_n": 10}
        settings = type("S", (), {"consult_enabled": False, "consult_top_n": 10})()
        with patch("server.trading.consult_settings.get_settings", return_value=settings):
            resolved = await resolve_consult_config(cfg)
        self.assertFalse(resolved["consult_enabled"])
        self.assertTrue(resolved["skipped"])
        self.assertEqual(resolved["skipped_reason"], "env_disabled")

    async def test_ui_disabled_skips_consult(self) -> None:
        cfg = {"consult_enabled": False, "consult_top_n": 5}
        settings = type("S", (), {"consult_enabled": True, "consult_top_n": 10})()
        with patch("server.trading.consult_settings.get_settings", return_value=settings):
            resolved = await resolve_consult_config(cfg)
        self.assertFalse(resolved["consult_enabled"])
        self.assertEqual(resolved["skipped_reason"], "ui_disabled")

    async def test_top_n_clamped_to_env_and_ui(self) -> None:
        cfg = {"consult_enabled": True, "consult_top_n": 99}
        settings = type("S", (), {"consult_enabled": True, "consult_top_n": 3})()
        with patch("server.trading.consult_settings.get_settings", return_value=settings):
            resolved = await resolve_consult_config(cfg)
        self.assertEqual(resolved["consult_top_n"], 10)

    def test_clamp_consult_top_n_bounds(self) -> None:
        self.assertEqual(clamp_consult_top_n(1), 3)
        self.assertEqual(clamp_consult_top_n(3), 3)
        self.assertEqual(clamp_consult_top_n(10), 10)
        self.assertEqual(clamp_consult_top_n(99), 10)

    def test_disabled_payload_marks_skipped(self) -> None:
        payload = disabled_consult_payload(top_n=3, skipped_reason="env_disabled")
        self.assertTrue(payload["skipped"])
        self.assertTrue(payload["disabled"])
        self.assertEqual(payload["top_n"], 3)


if __name__ == "__main__":
    unittest.main()
