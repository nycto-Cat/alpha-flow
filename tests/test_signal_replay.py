"""Tests for signal-layer mechanical replay."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from server.trading.signal_replay import (
    SimPortfolio,
    SimPosition,
    _sellable,
    simulate_rebalance,
    summarize_replay,
)


class TestSignalReplaySim(unittest.TestCase):
    def test_t1_sell_blocked_same_day(self) -> None:
        t = date(2026, 7, 28)
        pos = SimPosition(quantity=200, cost=10.0, buys_on_date={t.isoformat(): 200})
        self.assertEqual(_sellable(pos, t), 0)
        self.assertEqual(_sellable(pos, date(2026, 7, 29)), 200)

    def test_rebalance_buy_then_no_same_day_sell(self) -> None:
        t = date(2026, 7, 28)
        portfolio = SimPortfolio(cash=10000.0)
        pool_targets = ["600519"]
        prices = {"600519": 40.0}
        portfolio, trades, _ = simulate_rebalance(
            portfolio,
            targets=pool_targets,
            prices=prices,
            trade_date=t,
            top_k=1,
            max_position_pct=40.0,
        )
        self.assertTrue(any(tr["side"] == "buy" for tr in trades))
        pos = portfolio.positions["600519"]
        self.assertEqual(_sellable(pos, t), 0)

    def test_summarize_replay_metrics(self) -> None:
        daily = [
            {"trade_date": "2026-07-01", "equity": 10000.0, "sell_amount": 0},
            {"trade_date": "2026-07-02", "equity": 10100.0, "sell_amount": 500},
            {"trade_date": "2026-07-03", "equity": 10050.0, "sell_amount": 0},
        ]
        bench = [
            {"trade_date": "2026-07-01", "equity": 10000.0},
            {"trade_date": "2026-07-02", "equity": 10050.0},
            {"trade_date": "2026-07-03", "equity": 10080.0},
        ]
        s = summarize_replay(daily, initial_cash=10000.0, bench_daily=bench)
        self.assertAlmostEqual(s["cumulative_return"], 0.005, places=4)
        self.assertIn("sharpe", s)
        self.assertIn("max_drawdown", s)


class TestSignalReplayNoSnapshot(unittest.TestCase):
    def test_module_has_no_stock_snapshots_import(self) -> None:
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "server" / "trading" / "signal_replay.py"
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("StockSnapshot", text)
        self.assertNotIn("from server.storage.models import StockSnapshot", text)


class TestSignalReplayDeterministic(unittest.IsolatedAsyncioTestCase):
    async def test_same_params_same_trades_with_mocks(self) -> None:
        from server.trading import signal_replay as sr

        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        calendar = [t1, t2]
        pool = {"items": [{"symbol": "600519", "score": 1.0}], "symbols": ["600519"], "rejected": [], "meta": {}}

        async def _bundle(*_a, **_k):
            return {}

        with (
            patch.object(sr, "trading_days_between", return_value=calendar),
            patch.object(sr, "build_market_bundle_asof", new=AsyncMock(return_value={})),
            patch("server.trading.candidate_pool.build_candidate_pool", return_value=pool),
            patch.object(
                sr,
                "_load_closes",
                new=AsyncMock(
                    return_value={
                        "600519": {t1.isoformat(): 100.0, t2.isoformat(): 101.0},
                        "000300": {t1.isoformat(): 4000.0, t2.isoformat(): 4010.0},
                    }
                ),
            ),
            patch.object(sr, "persist_signal_replay", new=AsyncMock(return_value="x")),
        ):
            r1 = await sr.run_signal_replay(
                start=t1,
                end=t2,
                top_k=1,
                initial_cash=10000.0,
                persist=False,
            )
            r2 = await sr.run_signal_replay(
                start=t1,
                end=t2,
                top_k=1,
                initial_cash=10000.0,
                persist=False,
            )
        self.assertEqual(r1["daily"], r2["daily"])
        self.assertEqual(r1["summary"], r2["summary"])


if __name__ == "__main__":
    unittest.main()
