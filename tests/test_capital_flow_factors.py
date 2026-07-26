"""Unit tests for capital_flows.pg alt-factor window math."""

from __future__ import annotations

import unittest

from server.research.capital_flow_factors import (
    compute_flow_price_corr,
    compute_net_inflow_ratio,
    pearson,
)
from server.research.alt_factors import ALT_FAMILIES, parse_alt_expression
from server.research.expression_engine import validate_expression


def _dates(n: int) -> list[str]:
    return [f"2026-07-{i:02d}" for i in range(1, n + 1)]


class TestPearsonAndFlowPriceCorr(unittest.TestCase):
    def test_divergent_series_negative_and_worsens(self) -> None:
        # 价涨资出：涨跌幅上行、净流入总体下行 → Pearson<0；更干净的反相更负
        dates = _dates(5)
        change = {d: float(i) for i, d in enumerate(dates)}  # 0..4 上涨
        mild_net = {dates[i]: v for i, v in enumerate([0.0, -0.5, 1.0, -1.5, -2.0])}
        strong_net = {dates[i]: v for i, v in enumerate([0.0, -1.0, -2.0, -3.0, -4.0])}
        empty_main = {d: None for d in dates}
        empty_est = {d: None for d in dates}

        mild = compute_flow_price_corr(change, empty_main, empty_est, mild_net, window=5)
        strong = compute_flow_price_corr(change, empty_main, empty_est, strong_net, window=5)
        self.assertTrue(mild)
        self.assertTrue(strong)
        last = dates[-1]
        self.assertLess(mild[last], 0)
        self.assertLess(strong[last], mild[last])

    def test_aligned_positive(self) -> None:
        dates = _dates(8)
        change = {d: float(i) for i, d in enumerate(dates)}
        net = {d: float(i) for i, d in enumerate(dates)}
        main = {d: None for d in dates}
        est = {d: None for d in dates}
        out = compute_flow_price_corr(change, main, est, net, window=5)
        self.assertGreater(out[dates[-1]], 0.5)


class TestNetInflowRatio(unittest.TestCase):
    def test_matches_hand(self) -> None:
        dates = _dates(5)
        nets = [10.0, -5.0, 20.0, 0.0, 15.0]
        amounts = [100.0, 100.0, 200.0, 50.0, 150.0]
        net = {d: nets[i] for i, d in enumerate(dates)}
        amt = {d: amounts[i] for i, d in enumerate(dates)}
        out = compute_net_inflow_ratio(net, amt, window=5)
        hand = sum(nets) / sum(amounts)
        self.assertAlmostEqual(out[dates[-1]], hand, places=9)

    def test_window_slice(self) -> None:
        dates = _dates(6)
        nets = [100.0, 10.0, -5.0, 20.0, 0.0, 15.0]
        amounts = [1000.0, 100.0, 100.0, 200.0, 50.0, 150.0]
        net = {d: nets[i] for i, d in enumerate(dates)}
        amt = {d: amounts[i] for i, d in enumerate(dates)}
        out = compute_net_inflow_ratio(net, amt, window=5)
        # last window uses indices 1..5
        hand = sum(nets[1:]) / sum(amounts[1:])
        self.assertAlmostEqual(out[dates[-1]], hand, places=9)


class TestFamilyRegistration(unittest.TestCase):
    def test_four_families_seeded_shape(self) -> None:
        for fam in ("flow_price_corr", "net_inflow_ratio", "inflow_streak", "main_net_ratio"):
            self.assertIn(fam, ALT_FAMILIES)
            self.assertEqual(ALT_FAMILIES[fam]["source"], "capital_flows.pg")
            op = ALT_FAMILIES[fam]["op"]
            n = ALT_FAMILIES[fam]["windows"][0]
            expr = f"Alt.{op}({n})"
            v = validate_expression(expr)
            self.assertTrue(v.get("ok"), v)
            parsed = parse_alt_expression(expr)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["family"], fam)

    def test_flow_price_corr_marked_reverse(self) -> None:
        p = parse_alt_expression("Alt.FlowPriceCorr(5)")
        assert p is not None
        self.assertTrue(p["reverse"])
        self.assertEqual(p["expected_sign"], -1)


class TestPearsonHelper(unittest.TestCase):
    def test_perfect_neg(self) -> None:
        xs = [1.0, 2.0, 3.0, 4.0]
        ys = [-1.0, -2.0, -3.0, -4.0]
        self.assertAlmostEqual(pearson(xs, ys) or 0, -1.0, places=6)


if __name__ == "__main__":
    unittest.main()
