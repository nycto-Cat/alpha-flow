"""Tests for prediction filter fallback and aggressive exit."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from server.trading.replay_exit_aggressive import apply_aggressive_exits
from server.trading.signal_replay import SimPortfolio, SimPosition


class TestPredictionFilterColdStart(unittest.IsolatedAsyncioTestCase):
    async def test_samples_insufficient_fallback_ma20(self) -> None:
        from server.trading.prediction_filter import evaluate_prediction_filter

        calendar = [date(2026, 7, 28), date(2026, 7, 29), date(2026, 7, 30)]
        index_closes = {
            "2026-07-27": 100.0,
            "2026-07-28": 101.0,
            "2026-07-29": 102.0,
        }
        with patch(
            "server.trading.prediction_filter._load_prediction_cards_before",
            new=AsyncMock(return_value=[]),
        ):
            blocked, _warning, meta = await evaluate_prediction_filter(
                date(2026, 7, 30),
                calendar,
                ["000001"],
                index_closes,
                lookback_days=5,
                min_samples=10,
            )
        self.assertEqual(meta.get("prediction_fallback"), "index_ma20")
        self.assertIn("fallback_market_filter", meta)


class TestAggressiveExit(unittest.IsolatedAsyncioTestCase):
    async def test_hard_stop_bypasses_llm(self) -> None:
        t = date(2026, 7, 29)
        portfolio = SimPortfolio(cash=1000.0)
        portfolio.positions["600519"] = SimPosition(
            quantity=100,
            cost=100.0,
            entry_date=date(2026, 7, 28).isoformat(),
            entry_price=100.0,
            buys_on_date={date(2026, 7, 28).isoformat(): 100},
        )
        llm_mock = AsyncMock(side_effect=AssertionError("LLM must not be called on hard_stop"))

        portfolio, trades, _, decisions, _warnings = await apply_aggressive_exits(
            portfolio,
            prices={"600519": 88.0},
            trade_date=t,
            calendar=[date(2026, 7, 28), t],
            hard_stop_pct=10.0,
            pool_symbols=["600519"],
            llm_fn=llm_mock,
        )
        sells = [tr for tr in trades if tr["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "hard_stop")
        llm_mock.assert_not_called()
        self.assertTrue(any(d.get("reason_code") == "hard_stop" for d in decisions))

    async def test_mock_llm_sell(self) -> None:
        t = date(2026, 7, 29)

        async def fake_llm(_bundle: dict, *, llm_model: str | None = None) -> tuple[dict, dict]:
            return (
                {
                    "summary": "take profit",
                    "actions": [{"symbol": "600519", "side": "sell", "rationale": "动量转弱"}],
                },
                {"ok": True},
            )

        portfolio = SimPortfolio(cash=1000.0)
        portfolio.positions["600519"] = SimPosition(
            quantity=100,
            cost=100.0,
            entry_date=date(2026, 7, 28).isoformat(),
            entry_price=100.0,
            buys_on_date={date(2026, 7, 28).isoformat(): 100},
        )
        portfolio, trades, _, decisions, _ = await apply_aggressive_exits(
            portfolio,
            prices={"600519": 102.0},
            trade_date=t,
            calendar=[date(2026, 7, 28), t],
            hard_stop_pct=10.0,
            pool_symbols=["600519"],
            llm_fn=fake_llm,
        )
        sells = [tr for tr in trades if tr["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "llm_sell")
        self.assertIn("动量", sells[0].get("rationale") or decisions[0].get("rationale", ""))
