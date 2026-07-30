"""Tests for replay budget formula and entry gates."""

from __future__ import annotations

import unittest
from datetime import date

from server.trading.replay_budget import (
    compute_per_position_budget,
    compute_price_ceiling,
    evaluate_entry_gates,
    pool_min_lot_cost,
    resolve_min_cash_reserve,
)
from server.trading.signal_replay import (
    SimPortfolio,
    SimPosition,
    build_affordable_targets,
    simulate_rule_based,
)


class TestReplayBudgetFormula(unittest.TestCase):
    def test_per_position_budget_cash_aware(self) -> None:
        b = compute_per_position_budget(10_000, 40.0, 3_000, 500)
        self.assertAlmostEqual(b, 2500.0)

    def test_ceiling_from_budget(self) -> None:
        info = compute_price_ceiling(10_000, 40.0, 10_000, 0)
        self.assertEqual(info["per_position_budget"], 4000.0)
        self.assertEqual(info["effective_price_ceiling"], 40.0)

    def test_paused_by_reserve_gate(self) -> None:
        gates = evaluate_entry_gates(800, 1000, 4000, 2000)
        self.assertTrue(gates["paused_by_reserve"])
        self.assertFalse(gates["budget_below_min_lot"])

    def test_budget_below_min_lot_gate(self) -> None:
        gates = evaluate_entry_gates(5000, 500, 1500, 2000)
        self.assertFalse(gates["paused_by_reserve"])
        self.assertTrue(gates["budget_below_min_lot"])

    def test_resolve_min_cash_reserve_default(self) -> None:
        reserve = resolve_min_cash_reserve(
            user_value=None,
            pool_symbols=["000001"],
            prices={"000001": 10.0},
        )
        self.assertGreater(reserve, 0)


class TestReplayContinueOnLowBudget(unittest.TestCase):
    def test_low_budget_skips_buy_replay_continues(self) -> None:
        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        portfolio = SimPortfolio(cash=1200.0)
        prices = {"000001": 5.0, "000002": 5.0}
        pool = {
            "items": [{"symbol": "000001", "score": 2.0}],
            "symbols": ["000001"],
            "meta": {},
        }
        targets, _, _, meta = build_affordable_targets(
            pool,
            prices,
            equity=1200.0,
            top_k=1,
            max_position_pct=40.0,
            available_cash=1200.0,
            min_cash_reserve=500.0,
        )
        per_budget = float(meta["per_position_budget"])
        self.assertAlmostEqual(per_budget, 480.0)
        min_lot = pool_min_lot_cost(["000001"], prices)
        gates = evaluate_entry_gates(1200, 500, per_budget, min_lot)
        self.assertTrue(gates["budget_below_min_lot"])

        portfolio, trades_d1, _, skipped_d1 = simulate_rule_based(
            portfolio,
            targets=targets or ["000001"],
            prices=prices,
            trade_date=t1,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=40.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=1,
            allow_entries=False,
            per_position_budget=per_budget,
            skip_entry_reason="budget_below_min_lot",
        )
        self.assertEqual(trades_d1, [])
        self.assertTrue(skipped_d1)

        portfolio.positions["000001"] = SimPosition(
            quantity=100,
            cost=10.0,
            entry_date=t1.isoformat(),
            entry_price=10.0,
            buys_on_date={t1.isoformat(): 100},
        )
        portfolio, trades_d2, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"000001": 9.0},
            trade_date=t2,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=40.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=1,
        )
        sells = [t for t in trades_d2 if t["side"] == "sell"]
        self.assertEqual(len(sells), 1)


class TestCashReserveRecovery(unittest.TestCase):
    def test_pause_then_sell_restores_entries(self) -> None:
        t1, t2, t3 = date(2026, 7, 28), date(2026, 7, 29), date(2026, 7, 30)
        cal = [t1, t2, t3]
        portfolio = SimPortfolio(cash=800.0)
        portfolio.positions["600519"] = SimPosition(
            quantity=100,
            cost=50.0,
            entry_date=t1.isoformat(),
            entry_price=50.0,
            buys_on_date={t1.isoformat(): 100},
        )
        gates = evaluate_entry_gates(800, 1000, 320, 5000)
        self.assertTrue(gates["paused_by_reserve"])

        portfolio, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=["000001"],
            prices={"600519": 55.0, "000001": 10.0},
            trade_date=t2,
            calendar=cal,
            top_k=1,
            max_position_pct=40.0,
            hold_days_max=5,
            take_profit_pct=50.0,
            stop_loss_pct=50.0,
            max_entries_per_day=1,
            allow_entries=False,
            skip_entry_reason="paused_by_reserve",
        )
        self.assertEqual(trades, [])

        portfolio, trades2, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 55.0},
            trade_date=t2,
            calendar=cal,
            top_k=1,
            max_position_pct=40.0,
            hold_days_max=5,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=1,
        )
        self.assertTrue(any(t["side"] == "sell" for t in trades2))
        self.assertGreater(portfolio.cash, 1000)

        gates2 = evaluate_entry_gates(portfolio.cash, 1000, min(10000 * 0.4, portfolio.cash - 1000), 1000)
        self.assertFalse(gates2["paused_by_reserve"])
