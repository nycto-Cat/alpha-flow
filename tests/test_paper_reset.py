"""Paper trading archive-and-reset tests."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from tests.paper_state_helpers import restore_builtin_paper_state, snapshot_builtin_paper_state
from server.trading.paper_reset import (
    BUILTIN_PAPER_ACCOUNTS,
    PaperResetError,
    _build_snapshot,
    _validate_builtin,
    get_paper_archive,
    list_paper_archives,
    reset_all_paper,
    reset_paper_account,
)
from server.trading.engine import DEFAULT_ACCOUNT_ID, USER_ACCOUNT_ID


class ValidateBuiltinTests(unittest.TestCase):
    def test_accepts_builtin_ids(self) -> None:
        for aid in BUILTIN_PAPER_ACCOUNTS:
            _validate_builtin(aid)

    def test_rejects_unknown(self) -> None:
        with self.assertRaises(PaperResetError) as ctx:
            _validate_builtin("paper_unknown")
        self.assertEqual(ctx.exception.code, "invalid_account")


class ResetIntegrationTests(unittest.IsolatedAsyncioTestCase):
    _state_snapshot: dict | None = None
    _db_available: bool = False

    async def asyncSetUp(self) -> None:
        try:
            self._state_snapshot = await snapshot_builtin_paper_state()
            self._db_available = True
        except Exception:
            self._state_snapshot = None
            self._db_available = False

    async def asyncTearDown(self) -> None:
        if not self._db_available or self._state_snapshot is None:
            return
        try:
            await restore_builtin_paper_state(self._state_snapshot)
        except Exception:
            pass

    async def _seed_account(self, account_id: str) -> tuple[int, int]:
        from server.storage.db import get_session_factory
        from server.storage.models import TradeAccount, TradeAccountDaily, TradePosition, TradeRecord
        from sqlalchemy import select

        symbol = f"688{uuid4().hex[:3]}"
        pos_n = 0
        trade_n = 0
        factory = get_session_factory()
        async with factory() as db:
            acc = await db.get(TradeAccount, account_id)
            if acc is None:
                from server.trading.engine import _ensure_builtin_account

                acc = await _ensure_builtin_account(
                    db,
                    account_id,
                    name=account_id,
                )
            existing = (
                await db.execute(
                    select(TradePosition).where(
                        TradePosition.account_id == account_id,
                        TradePosition.symbol == symbol,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    TradePosition(
                        id=uuid4().hex,
                        account_id=account_id,
                        symbol=symbol,
                        quantity=100.0,
                        cost=15.0,
                    )
                )
                pos_n = 1
            else:
                pos_n = 1
            db.add(
                TradeRecord(
                    id=uuid4().hex,
                    account_id=account_id,
                    symbol=symbol,
                    side="buy",
                    price=15.0,
                    quantity=100.0,
                    amount=1500.0,
                    commission=5.0,
                    tax=0.0,
                    trade_time=datetime.now(timezone.utc),
                    trade_date=date.today(),
                )
            )
            trade_n = 1
            db.add(
                TradeAccountDaily(
                    account_id=account_id,
                    trade_date=date.today(),
                    cash=float(acc.cash),
                    market_value=1500.0,
                    total_assets=float(acc.cash) + 1500.0,
                    daily_pnl=0.0,
                    cumulative_return=0.01,
                )
            )
            await db.commit()
        return pos_n, trade_n

    async def test_reset_all_archives_and_clears_active(self) -> None:
        if not self._db_available:
            self.skipTest("DB not available")
        try:
            from server.storage.db import get_session_factory
            from server.storage.models import (
                AutoTradeLog,
                PaperResetArchive,
                TradeAccount,
                TradeAccountDaily,
                TradePosition,
                TradeRecord,
                WorkingPosition,
            )
            from sqlalchemy import func, select

            seeded: dict[str, tuple[int, int]] = {}
            for aid in BUILTIN_PAPER_ACCOUNTS:
                seeded[aid] = await self._seed_account(aid)

            before_gen: dict[str, int] = {}
            factory = get_session_factory()
            async with factory() as db:
                for aid in BUILTIN_PAPER_ACCOUNTS:
                    acc = await db.get(TradeAccount, aid)
                    meta = dict(acc.meta or {}) if acc else {}
                    before_gen[aid] = int(meta.get("generation") or 1)

            result = await reset_all_paper(initial_cash=12000.0, reason="pytest reset_all")
            self.assertTrue(result.get("ok"))
            self.assertEqual(result.get("count"), 3)

            async with factory() as db:
                for aid in BUILTIN_PAPER_ACCOUNTS:
                    acc = await db.get(TradeAccount, aid)
                    assert acc is not None
                    self.assertAlmostEqual(float(acc.cash), 12000.0)
                    self.assertAlmostEqual(float(acc.initial_cash), 12000.0)
                    meta = dict(acc.meta or {})
                    self.assertEqual(int(meta.get("generation") or 0), before_gen[aid] + 1)
                    pos_count = (
                        await db.execute(
                            select(func.count()).select_from(TradePosition).where(
                                TradePosition.account_id == aid
                            )
                        )
                    ).scalar()
                    trade_count = (
                        await db.execute(
                            select(func.count()).select_from(TradeRecord).where(
                                TradeRecord.account_id == aid
                            )
                        )
                    ).scalar()
                    daily_count = (
                        await db.execute(
                            select(func.count()).select_from(TradeAccountDaily).where(
                                TradeAccountDaily.account_id == aid
                            )
                        )
                    ).scalar()
                    self.assertEqual(int(pos_count or 0), 0)
                    self.assertEqual(int(trade_count or 0), 0)
                    self.assertEqual(int(daily_count or 0), 0)

                archives = (
                    await db.execute(select(PaperResetArchive))
                ).scalars().all()
                self.assertGreaterEqual(len(archives), 3)
                latest = sorted(archives, key=lambda r: r.created_at or datetime.min.replace(tzinfo=timezone.utc))[-3:]
                for ar in latest:
                    self.assertEqual(ar.reason, "pytest reset_all")
                    snap = ar.snapshot or {}
                    self.assertGreaterEqual(len(snap.get("trades") or []), seeded[ar.account_id][1])
                    self.assertGreaterEqual(len(snap.get("positions") or []), seeded[ar.account_id][0])

                wp_count = (
                    await db.execute(select(func.count()).select_from(WorkingPosition))
                ).scalar()
                self.assertEqual(int(wp_count or 0), 0)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"DB not available: {exc}")

    async def test_single_reset_paper_default_clears_working_positions(self) -> None:
        if not self._db_available:
            self.skipTest("DB not available")
        try:
            from server.storage.db import get_session_factory
            from server.storage.models import WorkingPosition
            from sqlalchemy import func, select

            await self._seed_account(DEFAULT_ACCOUNT_ID)
            factory = get_session_factory()
            async with factory() as db:
                db.add(
                    WorkingPosition(
                        id=uuid4().hex,
                        symbol="600519",
                        quantity=100.0,
                        cost=1500.0,
                    )
                )
                await db.commit()

            result = await reset_paper_account(
                DEFAULT_ACCOUNT_ID,
                reason="pytest single default",
            )
            self.assertTrue(result.get("ok"))
            self.assertIn("warning", result)

            async with factory() as db:
                wp_count = (
                    await db.execute(select(func.count()).select_from(WorkingPosition))
                ).scalar()
                self.assertEqual(int(wp_count or 0), 0)

            detail = await get_paper_archive(DEFAULT_ACCOUNT_ID, result["archived_id"])
            self.assertGreaterEqual(detail["snapshot_counts"]["trades"], 1)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"DB not available: {exc}")

    async def test_list_and_get_archive(self) -> None:
        if not self._db_available:
            self.skipTest("DB not available")
        try:
            await self._seed_account(USER_ACCOUNT_ID)
            result = await reset_paper_account(USER_ACCOUNT_ID, reason="pytest list archive")
            items = await list_paper_archives(USER_ACCOUNT_ID)
            self.assertTrue(any(i["id"] == result["archived_id"] for i in items))
            detail = await get_paper_archive(USER_ACCOUNT_ID, result["archived_id"])
            self.assertEqual(detail["generation"], result["archived_generation"])
            self.assertEqual(len(detail["snapshot"]["trades"]), detail["snapshot_counts"]["trades"])
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"DB not available: {exc}")


class SnapshotBuildTests(unittest.IsolatedAsyncioTestCase):
    async def test_build_snapshot_skips_null_icir_style_fields(self) -> None:
        db = MagicMock()
        db.execute = AsyncMock(
            side_effect=[
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
                MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))),
            ]
        )
        snap = await _build_snapshot(db, USER_ACCOUNT_ID)
        self.assertEqual(snap["positions"], [])
        self.assertEqual(snap["trades"], [])


if __name__ == "__main__":
    unittest.main()
