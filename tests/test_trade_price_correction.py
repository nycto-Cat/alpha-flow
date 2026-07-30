"""Unit tests for trade price correction ledger logic."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from uuid import uuid4

from server.trading.ledger_rebuild import replay_records
from server.trading.price_correction import _price_cash_diff


class TestPriceCashDiff(unittest.TestCase):
    def test_buy_refund_when_lowered(self) -> None:
        d = _price_cash_diff("buy", 10.0, 8.0, 100)
        self.assertEqual(d, 200.0)

    def test_sell_opposite_sign(self) -> None:
        d = _price_cash_diff("sell", 10.0, 8.0, 100)
        self.assertEqual(d, -200.0)


class TestReplayWeightedAverage(unittest.TestCase):
    def test_two_buys_correct_second_via_replay(self) -> None:
        r1 = SimpleNamespace(
            side="buy", symbol="600519", quantity=100, price=10.0, amount=1000, commission=5, tax=0
        )
        r2 = SimpleNamespace(
            side="buy", symbol="600519", quantity=100, price=20.0, amount=2000, commission=5, tax=0
        )
        cash, pos = replay_records([r1, r2], 10000.0)
        self.assertAlmostEqual(pos["600519"]["cost"], 15.0, places=4)
        self.assertEqual(pos["600519"]["quantity"], 200)
        # correct r2 to 18
        r2.price = 18.0
        r2.amount = 1800
        cash2, pos2 = replay_records([r1, r2], 10000.0)
        self.assertAlmostEqual(pos2["600519"]["cost"], 14.0, places=4)
        self.assertGreater(cash2, cash)


class TestCorrectTradePriceIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from server.storage.db import get_session_factory
        from server.storage.models import TradeAccount, TradeRecord

        self.account_id = f"test_corr_{uuid4().hex[:8]}"
        self.factory = get_session_factory()
        async with self.factory() as db:
            db.add(
                TradeAccount(
                    id=self.account_id,
                    type="paper",
                    cash=10000.0,
                    initial_cash=10000.0,
                    meta={"name": "test"},
                )
            )
            await db.commit()

    async def asyncTearDown(self) -> None:
        from sqlalchemy import delete

        from server.storage.models import TradeAccount, TradePosition, TradePriceCorrection, TradeRecord

        async with self.factory() as db:
            await db.execute(delete(TradePriceCorrection).where(TradePriceCorrection.account_id == self.account_id))
            await db.execute(delete(TradeRecord).where(TradeRecord.account_id == self.account_id))
            await db.execute(delete(TradePosition).where(TradePosition.account_id == self.account_id))
            await db.execute(delete(TradeAccount).where(TradeAccount.id == self.account_id))
            await db.commit()

    async def _place_buy(self, price: float, qty: float = 100) -> str:
        from server.trading import engine as te

        r = await te.place_order(
            account_id=self.account_id,
            symbol="600519",
            side="buy",
            quantity=qty,
            price=price,
        )
        return str(r["order"]["id"])

    async def test_scenario_a_lower_buy_increases_cash(self) -> None:
        from server.trading.price_correction import correct_trade_price

        tid = await self._place_buy(50.0)
        async with self.factory() as db:
            from server.storage.models import TradeAccount

            acc = await db.get(TradeAccount, self.account_id)
            cash_before = float(acc.cash)
        out = await correct_trade_price(
            tid, new_price=40.0, reason="录入价偏高", idempotency_key=f"k-{uuid4().hex}"
        )
        self.assertTrue(out["ok"])
        self.assertGreater(out["after"]["cash"], cash_before)
        self.assertLess(out["after"]["position"]["cost"], 50.0)

    async def test_scenario_b_reject_negative_cash(self) -> None:
        from server.trading.engine import OrderError
        from server.trading.price_correction import correct_trade_price

        tid = await self._place_buy(10.0, qty=100)
        with self.assertRaises(OrderError):
            await correct_trade_price(tid, new_price=500.0, reason="改太贵应拒绝")

    async def test_idempotency_key(self) -> None:
        from server.trading.price_correction import correct_trade_price

        tid = await self._place_buy(30.0)
        key = f"idem-{uuid4().hex}"
        a = await correct_trade_price(tid, new_price=25.0, reason="一次", idempotency_key=key)
        b = await correct_trade_price(tid, new_price=25.0, reason="一次", idempotency_key=key)
        self.assertTrue(b.get("idempotent"))
        self.assertEqual(a["correction_id"], b["correction_id"])


if __name__ == "__main__":
    unittest.main()
