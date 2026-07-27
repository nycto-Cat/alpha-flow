"""Unit tests for factor eval coverage governance helpers."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from server.research.factors import (
    EVAL_META_FAILED,
    STATUS_PENDING_DATA,
    STATUS_UNEVALUATED,
    STATUS_VALID,
    _BATCH_SIZE_DEFAULT,
    _display_coverage,
    _pending_reason_for_family,
    evaluate_factor_via_toolkit,
)


class TestDisplayCoverage(unittest.TestCase):
    def test_pending_data_with_reason(self) -> None:
        row = SimpleNamespace(status=STATUS_PENDING_DATA, meta={"pending_reason": "缺 capital_flows 数据"})
        cov, label, detail = _display_coverage(row, None)
        self.assertEqual(cov, "pending_data")
        self.assertEqual(label, "待数据")
        self.assertIn("capital_flows", detail or "")

    def test_eval_failed_not_unevaluated(self) -> None:
        row = SimpleNamespace(status=STATUS_UNEVALUATED, meta={})
        latest = SimpleNamespace(meta={"status": EVAL_META_FAILED, "error": "bad expr"}, ic=None, icir=None)
        cov, label, detail = _display_coverage(row, latest)
        self.assertEqual(cov, "eval_failed")
        self.assertEqual(label, "评估失败")
        self.assertEqual(detail, "bad expr")

    def test_never_evaluated(self) -> None:
        row = SimpleNamespace(status=STATUS_UNEVALUATED, meta={})
        cov, label, detail = _display_coverage(row, None)
        self.assertEqual(cov, "unevaluated")
        self.assertEqual(label, "未评估")
        self.assertIsNone(detail)

    def test_done_valid(self) -> None:
        row = SimpleNamespace(status=STATUS_VALID, meta={})
        latest = SimpleNamespace(meta={"primary": True}, ic=0.05, icir=0.5)
        cov, label, _ = _display_coverage(row, latest)
        self.assertEqual(cov, "done")
        self.assertEqual(label, "有效")


class TestPendingReasons(unittest.TestCase):
    def test_family_reasons(self) -> None:
        self.assertIn("capital_flows", _pending_reason_for_family("flow_price_corr"))
        self.assertIn("money_flow", _pending_reason_for_family("money_flow"))
        self.assertIn("stock_daily", _pending_reason_for_family("Price"))


class TestEvaluateToolkitFailsHard(unittest.TestCase):
    def test_empty_formula_raises(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            evaluate_factor_via_toolkit("x", "")
        self.assertIn("empty", str(ctx.exception).lower())

    def test_bad_expression_raises(self) -> None:
        with patch(
            "server.research.factor_mining.evaluate_expression",
            return_value={"ok": False, "error": "parse error"},
        ), patch(
            "server.research.date_window.resolve_research_window_iso",
            return_value=("2024-01-01", "2025-01-01"),
        ):
            with self.assertRaises(ValueError) as ctx:
                evaluate_factor_via_toolkit("bad", "NOT_A_VALID_EXPR()")
            self.assertIn("parse error", str(ctx.exception))


class TestBatchDefault(unittest.TestCase):
    def test_default_is_50(self) -> None:
        self.assertEqual(_BATCH_SIZE_DEFAULT, 50)


if __name__ == "__main__":
    unittest.main()
