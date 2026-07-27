"""Tests for paper-trading fee / P&L dual口径 (example: buy 4.46 × 100)."""

from __future__ import annotations

import unittest

from server.trading.fees import (
    break_even_sell_price,
    diluted_cost,
    position_metrics,
)


class TestExampleCase(unittest.TestCase):
    """本例：买入价 4.46、数量 100 → 摊薄 4.51、现价 4.52 → 毛 6 / 净 1、保本≈4.563。"""

    def test_diluted_and_breakeven(self) -> None:
        d = diluted_cost(4.46, 100)
        self.assertAlmostEqual(d, 4.51, places=2)
        be = break_even_sell_price(4.46, 100)
        # 456 / 99.95 ≈ 4.5623（用户口径 ≈4.563）
        self.assertAlmostEqual(be, 4.563, places=2)

    def test_gross_net_and_warn(self) -> None:
        m = position_metrics(buy_price=4.46, quantity=100, last=4.52)
        self.assertAlmostEqual(m["diluted_cost"], 4.51, places=2)
        self.assertAlmostEqual(m["gross_pnl"], 6.0, places=2)
        self.assertAlmostEqual(m["net_pnl"], 1.0, places=2)
        self.assertAlmostEqual(m["break_even_sell"], 4.563, places=2)
        # 毛正净负 requires net < 0; at 4.52 net is still +1
        self.assertFalse(m["gross_positive_net_negative"])

    def test_warn_when_between_buy_and_diluted(self) -> None:
        # 现价 4.48：相对买入价赚、相对摊薄亏
        m = position_metrics(buy_price=4.46, quantity=100, last=4.48)
        self.assertGreater(m["gross_pnl"], 0)
        self.assertLess(m["net_pnl"], 0)
        self.assertTrue(m["gross_positive_net_negative"])


if __name__ == "__main__":
    unittest.main()
