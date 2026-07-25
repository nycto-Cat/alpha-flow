"""Prediction list dedupe helpers."""

from __future__ import annotations

import asyncio
import unittest

from server.research.composite import _to_a_code, persist_prediction_cards


class TestPredictionDedupe(unittest.TestCase):
    def test_to_a_code_normalizes_prefix(self) -> None:
        self.assertEqual(_to_a_code("SH600362"), "600362")
        self.assertEqual(_to_a_code("600362"), "600362")

    def test_persist_skips_when_skipped_result(self) -> None:
        out = asyncio.run(persist_prediction_cards({"ok": False, "skipped": True}))
        self.assertEqual(out["saved"], 0)
        self.assertEqual(out.get("replaced"), 0)


if __name__ == "__main__":
    unittest.main()
