"""Unit tests: no silent 600519 defaults for tools / symbol extraction."""

from __future__ import annotations

import unittest

from server.core.orchestrator import (
    OrchStep,
    _extract_symbols,
    _guess_symbol_or_none,
    _has_explicit_moutai,
    _plan_covers_index_theme,
    _plan_is_moutai_only,
)
from server.core.tools import query_financials, query_quote
from server.plugins import akshare_bridge


class TestMissingSymbolTools(unittest.TestCase):
    def test_demo_query_financials_missing_symbol(self) -> None:
        tr = query_financials(None)
        self.assertEqual(tr.data.get("error"), "missing symbol")
        self.assertIn("缺少 symbol", tr.summary)
        self.assertNotIn("600519", tr.summary)

    def test_demo_query_quote_missing_symbol(self) -> None:
        tr = query_quote("")
        self.assertEqual(tr.data.get("error"), "missing symbol")

    def test_akshare_query_financials_missing_symbol(self) -> None:
        tr = akshare_bridge.query_financials(None)
        self.assertEqual(tr.data.get("error"), "missing symbol")
        self.assertNotIn("茅台", tr.summary)


class TestExtractSymbols(unittest.TestCase):
    def test_semiconductor_theme_no_moutai(self) -> None:
        task = "\u5206\u6790\u4e00\u4e0b\u534a\u5bfc\u4f53\u884c\u4e1a\u57fa\u672c\u9762"
        syms = _extract_symbols(task)
        self.assertTrue(syms)
        self.assertNotIn("600519", syms)

    def test_empty_task_no_moutai(self) -> None:
        one = _guess_symbol_or_none("hello market chat")
        self.assertIsNone(one)

    def test_explicit_moutai_ok(self) -> None:
        task = "\u5206\u6790\u8d35\u5dde\u8305\u53f0"
        self.assertEqual(_guess_symbol_or_none(task), "600519")
        self.assertEqual(_extract_symbols(task), ["600519"])


class TestMoutaiPlanGuard(unittest.TestCase):
    def test_fundamental_moutai_only_rejected(self) -> None:
        steps = [
            OrchStep(1, "财务", "fundamental_researcher", "query_financials", {"symbol": "600519"}),
            OrchStep(2, "公告", "fundamental_researcher", "query_announcements", {"symbol": "600519"}),
        ]
        self.assertTrue(_plan_is_moutai_only(steps))
        # "分析一下光伏行业几只龙头基本面" — no explicit 茅台
        task = "\u5206\u6790\u4e00\u4e0b\u5149\u4f0f\u884c\u4e1a\u51e0\u53ea\u9f99\u5934\u57fa\u672c\u9762"
        self.assertFalse(_has_explicit_moutai(task))
        self.assertFalse(_plan_covers_index_theme(steps, task))

    def test_explicit_moutai_allowed(self) -> None:
        steps = [
            OrchStep(1, "财务", "fundamental_researcher", "query_financials", {"symbol": "600519"}),
        ]
        task = "\u5206\u6790\u8d35\u5dde\u8305\u53f0\u57fa\u672c\u9762"
        self.assertTrue(_plan_covers_index_theme(steps, task))


if __name__ == "__main__":
    unittest.main()
