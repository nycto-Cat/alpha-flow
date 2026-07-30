"""Unit tests for paper state corrections (immutable trade records)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server.trading.engine import OrderError, place_order
from server.trading.state_correction import (
    correct_cash,
    correct_position_cost,
    position_cost_cash_diff,
    reconcile_account_cash,
)


class TestPositionCostCashDiff(unittest.TestCase):
    def test_lower_cost_refunds_cash(self) -> None:
        self.assertEqual(position_cost_cash_diff(10.0, 8.0, 100), 200.0)

    def test_higher_cost_takes_cash(self) -> None:
        self.assertEqual(position_cost_cash_diff(8.0, 10.0, 100), -200.0)


class TestStateCorrectionIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from server.storage.db import get_session_factory
        from server.storage.models import TradeAccount

        self.account_id = f"test_state_{uuid4().hex[:8]}"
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

        from server.storage.models import StateCorrection, TradeAccount, TradePosition, TradeRecord

        async with self.factory() as db:
            await db.execute(delete(StateCorrection).where(StateCorrection.account_id == self.account_id))
            await db.execute(delete(TradeRecord).where(TradeRecord.account_id == self.account_id))
            await db.execute(delete(TradePosition).where(TradePosition.account_id == self.account_id))
            await db.execute(delete(TradeAccount).where(TradeAccount.id == self.account_id))
            await db.commit()

    async def _buy(
        self,
        price: float,
        qty: float = 100,
        symbol: str = "600519",
        *,
        days_ago: int = 1,
    ) -> None:
        ts = datetime.now(timezone.utc) - timedelta(days=days_ago)
        await place_order(
            account_id=self.account_id,
            symbol=symbol,
            side="buy",
            quantity=qty,
            price=price,
            trade_time=ts,
        )

    async def _sell(
        self,
        price: float,
        qty: float = 100,
        symbol: str = "600519",
        *,
        days_ago: int = 0,
    ) -> None:
        ts = datetime.now(timezone.utc) - timedelta(days=days_ago)
        await place_order(
            account_id=self.account_id,
            symbol=symbol,
            side="sell",
            quantity=qty,
            price=price,
            trade_time=ts,
        )

    async def _position_cost(self, symbol: str = "600519") -> float:
        from sqlalchemy import select

        from server.storage.models import TradePosition

        async with self.factory() as db:
            row = (
                await db.execute(
                    select(TradePosition).where(
                        TradePosition.account_id == self.account_id,
                        TradePosition.symbol == symbol,
                    )
                )
            ).scalar_one_or_none()
            return float(row.cost) if row else 0.0

    async def _cash(self) -> float:
        from server.storage.models import TradeAccount

        async with self.factory() as db:
            acc = await db.get(TradeAccount, self.account_id)
            return float(acc.cash)

    async def test_scenario_a_lower_cost_increases_cash(self) -> None:
        await self._buy(50.0)
        cost = await self._position_cost()
        cash_before = await self._cash()
        out = await correct_position_cost(
            self.account_id,
            "600519",
            new_cost_price=40.0,
            reason="录入价偏高",
            expected_cost_price=cost,
        )
        self.assertTrue(out["ok"])
        self.assertGreater(await self._cash(), cash_before)
        self.assertLess(out["after"]["position"]["cost_price"], cost)

    async def test_scenario_b_reject_negative_cash(self) -> None:
        await self._buy(10.0, qty=100)
        cost = await self._position_cost()
        with self.assertRaises(OrderError):
            await correct_position_cost(
                self.account_id,
                "600519",
                new_cost_price=500.0,
                reason="改太高应拒绝",
                expected_cost_price=cost,
            )

    async def test_scenario_c_interleaved_trades_unchanged(self) -> None:
        from sqlalchemy import select

        from server.storage.models import TradeRecord

        await self._buy(20.0, qty=100, days_ago=2)
        await self._buy(30.0, qty=100, days_ago=2)
        await self._sell(25.0, qty=100, days_ago=1)
        async with self.factory() as db:
            before = (await db.execute(select(TradeRecord).where(TradeRecord.account_id == self.account_id))).scalars().all()
            prices_before = [(r.symbol, r.side, r.price, r.quantity) for r in before]
        cost = await self._position_cost()
        await correct_position_cost(
            self.account_id,
            "600519",
            new_cost_price=cost - 2.0,
            reason="交错后改成本",
            expected_cost_price=cost,
        )
        async with self.factory() as db:
            after = (await db.execute(select(TradeRecord).where(TradeRecord.account_id == self.account_id))).scalars().all()
            prices_after = [(r.symbol, r.side, r.price, r.quantity) for r in after]
        self.assertEqual(prices_before, prices_after)
        rec = await reconcile_account_cash(self.account_id)
        self.assertTrue(rec["ok"], rec.get("message"))

    async def test_scenario_d_correct_cash(self) -> None:
        await self._buy(10.0, qty=100)
        cash = await self._cash()
        target = cash + 500.0
        out = await correct_cash(
            self.account_id,
            new_cash=target,
            reason="手工录入错账",
            expected_cash=cash,
        )
        self.assertTrue(out["ok"])
        self.assertAlmostEqual(await self._cash(), target, places=2)
        self.assertGreater(out["after"]["total_assets"], out["before"]["total_assets"])

    async def test_stale_state_on_repeat(self) -> None:
        await self._buy(15.0)
        cost = await self._position_cost()
        await correct_position_cost(
            self.account_id,
            "600519",
            new_cost_price=12.0,
            reason="第一次",
            expected_cost_price=cost,
        )
        with self.assertRaises(OrderError) as ctx:
            await correct_position_cost(
                self.account_id,
                "600519",
                new_cost_price=11.0,
                reason="重复",
                expected_cost_price=cost,
            )
        self.assertEqual(ctx.exception.code, "stale_state")

    async def test_reconcile_invariant(self) -> None:
        await self._buy(25.0, qty=100)
        cost = await self._position_cost()
        await correct_position_cost(
            self.account_id,
            "600519",
            new_cost_price=22.0,
            reason="对账测试",
            expected_cost_price=cost,
        )
        cash = await self._cash()
        await correct_cash(
            self.account_id,
            new_cash=cash + 10.0,
            reason="对账测试现金",
            expected_cash=cash,
        )
        rec = await reconcile_account_cash(self.account_id)
        self.assertTrue(rec["ok"])


if __name__ == "__main__":
    unittest.main()
