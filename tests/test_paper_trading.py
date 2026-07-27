"""Paper trading engine rules: lots, T+1, fees, cash check."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from server.trading.engine import (
    OrderError,
    buy_cash_needed,
    sell_cash_proceeds,
    validate_lot,
)
from server.trading.fees import COMMISSION_MIN, commission_for_notional, sell_fees


class TestLotAndFees(unittest.TestCase):
    def test_reject_non_lot(self) -> None:
        with self.assertRaises(OrderError) as ctx:
            validate_lot(150)
        self.assertEqual(ctx.exception.code, "lot_size")

    def test_accept_lot(self) -> None:
        validate_lot(100)
        validate_lot(200)

    def test_commission_floor_5(self) -> None:
        # 4.46 * 100 = 446 → 446 * 0.00025 = 0.1115 → floor 5
        c = commission_for_notional(446)
        self.assertEqual(c, COMMISSION_MIN)
        buy = buy_cash_needed(4.46, 100)
        self.assertEqual(buy["commission"], 5.0)
        self.assertAlmostEqual(buy["total_debit"], 451.0, places=2)

    def test_stamp_tax_sell_only(self) -> None:
        buy = buy_cash_needed(10.0, 100)
        self.assertEqual(buy["tax"], 0.0)
        sell = sell_cash_proceeds(10.0, 100)
        self.assertGreater(sell["tax"], 0)
        self.assertAlmostEqual(sell["tax"], 10.0 * 100 * 0.0005, places=4)
        fees = sell_fees(10.0, 100)
        self.assertEqual(fees["stamp_tax"], sell["tax"])

    def test_insufficient_cash_math(self) -> None:
        need = buy_cash_needed(50.0, 100)["total_debit"]
        cash = 100.0
        self.assertLess(cash, need)


class TestPlaceOrderRules(unittest.IsolatedAsyncioTestCase):
    async def test_e2e_buy_t1_block_then_sell(self) -> None:
        """Buy → same-day sell rejected → next-day sell OK; cash/fees reconcile."""
        from server.trading import engine as te

        account_id = f"test_paper_{uuid4().hex[:8]}"
        symbol = "688888"  # unlikely live holding
        buy_price = 10.0
        qty = 100

        # Lightweight in-DB path if available; otherwise skip
        try:
            from server.storage.db import get_session_factory
            from server.storage.models import TradeAccount

            factory = get_session_factory()
            async with factory() as db:
                db.add(
                    TradeAccount(
                        id=account_id,
                        type="paper",
                        cash=10000.0,
                        initial_cash=10000.0,
                    )
                )
                await db.commit()
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"DB not available: {exc}")

        day0 = datetime(2026, 7, 27, 10, 0, tzinfo=timezone.utc)
        day1 = day0 + timedelta(days=1)

        with patch.object(te, "latest_price", new=AsyncMock(return_value=buy_price)):
            buy = await te.place_order(
                account_id=account_id,
                symbol=symbol,
                side="buy",
                quantity=qty,
                price=buy_price,
                trade_time=day0,
            )
        self.assertTrue(buy["ok"])
        cash_after_buy = buy["account"]["cash"]
        expected_debit = buy_cash_needed(buy_price, qty)["total_debit"]
        self.assertAlmostEqual(cash_after_buy, 10000.0 - expected_debit, places=2)

        with self.assertRaises(te.OrderError) as blocked:
            await te.place_order(
                account_id=account_id,
                symbol=symbol,
                side="sell",
                quantity=qty,
                price=11.0,
                trade_time=day0,
            )
        self.assertEqual(blocked.exception.code, "t1_locked")

        sell_price = 11.0
        sell = await te.place_order(
            account_id=account_id,
            symbol=symbol,
            side="sell",
            quantity=qty,
            price=sell_price,
            trade_time=day1,
        )
        self.assertTrue(sell["ok"])
        proceeds = sell_cash_proceeds(sell_price, qty)
        expected_cash = cash_after_buy + proceeds["total_credit"]
        self.assertAlmostEqual(sell["account"]["cash"], expected_cash, places=2)
        self.assertIsNone(sell["position"])

        orders = await te.list_orders(account_id=account_id, days=30)
        self.assertEqual(len(orders), 2)
        sides = {o["side"] for o in orders}
        self.assertEqual(sides, {"buy", "sell"})
        buy_rec = next(o for o in orders if o["side"] == "buy")
        sell_rec = next(o for o in orders if o["side"] == "sell")
        self.assertEqual(buy_rec["commission"], 5.0)
        self.assertEqual(buy_rec["tax"], 0.0)
        self.assertGreater(sell_rec["tax"], 0)
        self.assertEqual(sell_rec["commission"], commission_for_notional(sell_price * qty))

        # cleanup — only this account + test symbol
        from sqlalchemy import delete

        from server.storage.models import TradeAccount, TradePosition, TradeRecord

        factory = get_session_factory()
        async with factory() as db:
            await db.execute(delete(TradeRecord).where(TradeRecord.account_id == account_id))
            await db.execute(
                delete(TradePosition).where(
                    TradePosition.account_id == account_id,
                    TradePosition.symbol == symbol,
                )
            )
            await db.execute(delete(TradeAccount).where(TradeAccount.id == account_id))
            await db.commit()


if __name__ == "__main__":
    unittest.main()
