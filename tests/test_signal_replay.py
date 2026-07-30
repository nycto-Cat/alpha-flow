"""Tests for signal-layer mechanical replay."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from server.trading.signal_replay import (
    SimPortfolio,
    SimPosition,
    _count_priced,
    _entry_blocked_note,
    _pool_empty_reason,
    _sellable,
    _trading_days_held,
    apply_price_missing_warning,
    build_affordable_targets,
    build_no_trade_reasons,
    aggregate_no_trade_reasons,
    compute_price_ceiling,
    compute_trade_stats,
    simulate_rebalance,
    simulate_rule_based,
    summarize_replay,
)


class TestReplayDiagnostics(unittest.TestCase):
    def test_pool_empty_reason_cross_section(self) -> None:
        reason = _pool_empty_reason(
            {"count": 0, "meta": {}},
            {"skipped": True, "reason": "所有有效因子当日截面为空", "long": []},
        )
        self.assertEqual(reason, "empty_factor_cross_section")

    def test_count_priced(self) -> None:
        self.assertEqual(_count_priced(["600519", "000001"], {"000001": 10.0}), 1)

    def test_entry_blocked_note_legacy_shim(self) -> None:
        note = _entry_blocked_note(
            affordable_n=2,
            trades=[],
            skipped_buys=[{"reason": "lot_unaffordable"}],
        )
        self.assertIsNotNone(note)
        assert note is not None
        self.assertEqual(note["reasons"]["budget_insufficient"], 1)

    def test_build_no_trade_reasons_budget_insufficient(self) -> None:
        reasons = build_no_trade_reasons(
            pool_symbols=["600519"],
            exec_targets=["600519"],
            trades=[],
            skipped_buys=[{"symbol": "600519", "reason": "lot_unaffordable"}],
            allow_entries=True,
            held_syms=set(),
            unfilled_slots=0,
            entries_blocked_by_regime=0,
            regime_warning=None,
            use_llm=False,
            day_llm=None,
            llm_summary=None,
        )
        self.assertIsNotNone(reasons)
        assert reasons is not None
        self.assertEqual(reasons["counts"]["budget_insufficient"], 1)
        self.assertEqual(reasons["items"][0]["label"], "预算不足一手")

    def test_build_no_trade_reasons_regime_blocked(self) -> None:
        reasons = build_no_trade_reasons(
            pool_symbols=["600519", "000001"],
            exec_targets=["600519", "000001"],
            trades=[],
            skipped_buys=[],
            allow_entries=False,
            held_syms=set(),
            unfilled_slots=0,
            entries_blocked_by_regime=2,
            regime_warning="沪深300低于MA20",
            use_llm=False,
            day_llm=None,
            llm_summary=None,
        )
        self.assertIsNotNone(reasons)
        assert reasons is not None
        self.assertEqual(reasons["counts"]["regime_blocked"], 2)
        self.assertIn("MA20", reasons["items"][0]["detail"] or "")

    def test_build_no_trade_reasons_llm_rejected(self) -> None:
        reasons = build_no_trade_reasons(
            pool_symbols=["600519"],
            exec_targets=[],
            trades=[],
            skipped_buys=[],
            allow_entries=True,
            held_syms=set(),
            unfilled_slots=0,
            entries_blocked_by_regime=0,
            regime_warning=None,
            use_llm=True,
            day_llm={
                "pool_rejected": 1,
                "llm_rejected_items": [
                    {"symbol": "600519", "rationale": "市场弱势回避开仓"},
                ],
            },
            llm_summary="观望",
        )
        self.assertIsNotNone(reasons)
        assert reasons is not None
        self.assertEqual(reasons["counts"]["llm_rejected"], 1)
        self.assertIn("市场弱势", reasons["items"][0]["detail"] or "")

    def test_aggregate_no_trade_reasons(self) -> None:
        daily = [
            {"meta": {"no_trade_reasons": {"counts": {"llm_rejected": 2}}}},
            {"meta": {"no_trade_reasons": {"counts": {"regime_blocked": 1, "llm_rejected": 1}}}},
        ]
        dist = aggregate_no_trade_reasons(daily)
        self.assertEqual(dist["llm_rejected"], 3)
        self.assertEqual(dist["regime_blocked"], 1)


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
        portfolio, trades, _, skipped = simulate_rebalance(
            portfolio,
            targets=pool_targets,
            prices=prices,
            trade_date=t,
            top_k=1,
            max_position_pct=40.0,
        )
        self.assertTrue(any(tr["side"] == "buy" for tr in trades))
        self.assertEqual(skipped, [])
        pos = portfolio.positions["600519"]
        self.assertEqual(_sellable(pos, t), 0)

    def test_rebalance_records_lot_skip(self) -> None:
        t = date(2026, 7, 28)
        portfolio = SimPortfolio(cash=5000.0)
        prices = {"600519": 2000.0}
        portfolio, trades, _, skipped = simulate_rebalance(
            portfolio,
            targets=["600519"],
            prices=prices,
            trade_date=t,
            top_k=1,
            max_position_pct=100.0,
        )
        self.assertEqual(trades, [])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["symbol"], "600519")
        self.assertEqual(skipped[0]["reason"], "lot_unaffordable")
        self.assertEqual(skipped[0]["need"], 200000.0)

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


class TestSignalReplayAffordableTargets(unittest.TestCase):
    def test_affordable_first_selects_lower_ranked_cheaper_stocks(self) -> None:
        pool = {
            "items": [
                {"symbol": "600519", "score": 5.0},
                {"symbol": "000001", "score": 4.0},
                {"symbol": "000002", "score": 3.0},
                {"symbol": "000003", "score": 2.0},
                {"symbol": "000004", "score": 1.0},
            ],
            "symbols": ["600519", "000001", "000002", "000003", "000004"],
            "rejected": [],
            "meta": {},
        }
        prices = {
            "600519": 1480.0,
            "000001": 20.0,
            "000002": 15.0,
            "000003": 30.0,
            "000004": 10.0,
        }
        targets, skipped, unfilled, meta = build_affordable_targets(
            pool,
            prices,
            equity=5000.0,
            top_k=2,
            max_position_pct=100.0,
        )
        self.assertEqual(targets, ["000001", "000002"])
        self.assertEqual(skipped, [])
        self.assertEqual(unfilled, 0)
        self.assertEqual(meta["filtered_price_max"], 2)
        self.assertEqual(meta["filtered_by_price_n"], 2)
        self.assertEqual(meta["effective_price_ceiling"], 25.0)
        self.assertEqual(meta["price_missing"], [])

    def test_price_missing_recorded_in_meta(self) -> None:
        pool = {
            "items": [
                {"symbol": "600519", "score": 2.0},
                {"symbol": "000001", "score": 1.0},
            ],
            "symbols": ["600519", "000001"],
            "rejected": [],
            "meta": {},
        }
        prices = {"000001": 20.0}
        targets, skipped, unfilled, meta = build_affordable_targets(
            pool,
            prices,
            equity=10_000.0,
            top_k=2,
            max_position_pct=100.0,
        )
        self.assertEqual(targets, ["000001"])
        self.assertEqual(meta["price_missing"], ["600519"])
        self.assertEqual(skipped, [])
        self.assertEqual(unfilled, 1)

    def test_apply_price_missing_warning(self) -> None:
        daily = [
            {"meta": {"price_missing": ["600519"]}},
            {"meta": {"price_missing": ["600036"]}},
            {"meta": {"price_missing": []}},
        ]
        summary: dict = {}
        apply_price_missing_warning(summary, daily)
        self.assertEqual(summary["warning"], "日线价格数据覆盖不足，建议先运行日线回填")

        summary2: dict = {}
        apply_price_missing_warning(summary2, [{"meta": {"price_missing": ["600519"]}}, {"meta": {}}])
        self.assertNotIn("warning", summary2)

    def test_all_unaffordable_yields_unfilled_slots(self) -> None:
        pool = {
            "items": [
                {"symbol": "600519", "score": 2.0},
                {"symbol": "600036", "score": 1.0},
            ],
            "symbols": ["600519", "600036"],
            "rejected": [],
            "meta": {},
        }
        prices = {"600519": 1480.0, "600036": 1200.0}
        targets, skipped, unfilled, meta = build_affordable_targets(
            pool,
            prices,
            equity=5000.0,
            top_k=2,
            max_position_pct=100.0,
        )
        self.assertEqual(targets, [])
        self.assertEqual(skipped, [])
        self.assertEqual(unfilled, 2)
        self.assertEqual(meta["filtered_by_price_n"], 2)

    def test_price_max_filters_before_affordability(self) -> None:
        pool = {
            "items": [
                {"symbol": "000001", "score": 2.0},
                {"symbol": "000002", "score": 1.0},
            ],
            "symbols": ["000001", "000002"],
            "rejected": [],
            "meta": {},
        }
        prices = {"000001": 30.0, "000002": 20.0}
        targets, _skipped, unfilled, meta = build_affordable_targets(
            pool,
            prices,
            equity=10_000.0,
            top_k=2,
            max_position_pct=100.0,
            price_max=25.0,
        )
        self.assertEqual(targets, ["000002"])
        self.assertEqual(unfilled, 1)
        self.assertEqual(meta["filtered_price_max"], 1)

    def test_budget_ceiling_auto_derived_topk1_10k_40pct(self) -> None:
        info = compute_price_ceiling(10_000.0, top_k=1, max_position_pct=40.0)
        self.assertEqual(info["per_symbol_budget"], 4000.0)
        self.assertEqual(info["budget_ceiling"], 40.0)
        self.assertEqual(info["effective_price_ceiling"], 40.0)
        self.assertIn("4000", info["budget_explain"])

    def test_effective_ceiling_min_user_cap_and_budget(self) -> None:
        loose = compute_price_ceiling(10_000.0, top_k=1, max_position_pct=40.0, price_max=50.0)
        self.assertEqual(loose["effective_price_ceiling"], 40.0)
        tight = compute_price_ceiling(10_000.0, top_k=1, max_position_pct=40.0, price_max=30.0)
        self.assertEqual(tight["effective_price_ceiling"], 30.0)

    def test_max_position_pct_100_allows_higher_ceiling(self) -> None:
        info = compute_price_ceiling(10_000.0, top_k=1, max_position_pct=100.0)
        self.assertEqual(info["per_symbol_budget"], 10_000.0)
        self.assertEqual(info["effective_price_ceiling"], 100.0)

    def test_price_filter_at_pool_build_not_skipped_list(self) -> None:
        pool = {
            "items": [{"symbol": "600519", "score": 2.0}],
            "symbols": ["600519"],
            "rejected": [],
            "meta": {},
        }
        prices = {"600519": 53.0}
        targets, skipped, unfilled, meta = build_affordable_targets(
            pool,
            prices,
            equity=10_000.0,
            top_k=1,
            max_position_pct=40.0,
        )
        self.assertEqual(targets, [])
        self.assertEqual(skipped, [])
        self.assertEqual(unfilled, 1)
        self.assertEqual(meta["filtered_by_price_n"], 1)


class TestSignalReplayRuleBased(unittest.TestCase):
    def _held_position(self, entry: date, *, price: float = 100.0, qty: int = 100) -> SimPortfolio:
        portfolio = SimPortfolio(cash=500_000.0)
        pos = SimPosition(
            quantity=qty,
            cost=price,
            entry_date=entry.isoformat(),
            entry_price=price,
            buys_on_date={entry.isoformat(): qty},
        )
        portfolio.positions["600519"] = pos
        return portfolio

    def test_take_profit_exit(self) -> None:
        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        portfolio = self._held_position(t1)
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 106.0},
            trade_date=t2,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
        )
        sells = [t for t in trades if t["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "take_profit")

    def test_stop_loss_exit(self) -> None:
        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        portfolio = self._held_position(t1)
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 97.0},
            trade_date=t2,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
        )
        sells = [t for t in trades if t["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "stop_loss")

    def test_expired_exit(self) -> None:
        t1, t2, t3, t4 = date(2026, 7, 28), date(2026, 7, 29), date(2026, 7, 30), date(2026, 7, 31)
        cal = [t1, t2, t3, t4]
        portfolio = self._held_position(t1)
        self.assertEqual(_trading_days_held(t1, t4, cal), 3)
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 101.0},
            trade_date=t4,
            calendar=cal,
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
        )
        sells = [t for t in trades if t["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "expired")

    def test_entry_day_not_sellable(self) -> None:
        t1 = date(2026, 7, 28)
        portfolio = self._held_position(t1)
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 110.0},
            trade_date=t1,
            calendar=[t1],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
        )
        self.assertEqual(trades, [])
        self.assertEqual(_sellable(portfolio.positions["600519"], t1), 0)

    def test_trailing_stop_before_activate(self) -> None:
        t1, t2, t3 = date(2026, 7, 28), date(2026, 7, 29), date(2026, 7, 30)
        portfolio = self._held_position(t1)
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 101.0},
            trade_date=t2,
            calendar=[t1, t2, t3],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=5,
            take_profit_pct=10.0,
            stop_loss_pct=5.0,
            max_entries_per_day=2,
            trailing_enabled=True,
            trail_activate_pct=2.0,
            trail_pct=1.5,
        )
        self.assertEqual([t for t in trades if t["side"] == "sell"], [])

    def test_trailing_stop_triggers_on_drawdown(self) -> None:
        t1, t2, t3, t4 = date(2026, 7, 28), date(2026, 7, 29), date(2026, 7, 30), date(2026, 7, 31)
        cal = [t1, t2, t3, t4]
        portfolio = self._held_position(t1)
        # Day2: peak +3%
        simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 103.0},
            trade_date=t2,
            calendar=cal,
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=10,
            take_profit_pct=20.0,
            stop_loss_pct=20.0,
            max_entries_per_day=2,
            trailing_enabled=True,
            trail_activate_pct=2.0,
            trail_pct=1.5,
        )
        # Day3: drawdown from 103 to 101.4 = ~1.55% > 1.5%
        _, trades, _, _ = simulate_rule_based(
            portfolio,
            targets=[],
            prices={"600519": 101.4},
            trade_date=t3,
            calendar=cal,
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=10,
            take_profit_pct=20.0,
            stop_loss_pct=20.0,
            max_entries_per_day=2,
            trailing_enabled=True,
            trail_activate_pct=2.0,
            trail_pct=1.5,
        )
        sells = [t for t in trades if t["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "trailing")
        self.assertIn("hold_days", sells[0])
        self.assertIn("ret_pct", sells[0])

    def test_defaults_match_legacy_without_trailing(self) -> None:
        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        p1 = self._held_position(t1)
        p2 = self._held_position(t1)
        _, t_a, _, _ = simulate_rule_based(
            p1,
            targets=[],
            prices={"600519": 106.0},
            trade_date=t2,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
        )
        _, t_b, _, _ = simulate_rule_based(
            p2,
            targets=[],
            prices={"600519": 106.0},
            trade_date=t2,
            calendar=[t1, t2],
            top_k=1,
            max_position_pct=100.0,
            hold_days_max=3,
            take_profit_pct=5.0,
            stop_loss_pct=2.5,
            max_entries_per_day=2,
            allow_entries=True,
            trailing_enabled=False,
        )
        self.assertEqual(t_a, t_b)


class TestSignalReplayTradeStats(unittest.TestCase):
    def test_trade_stats_expectancy(self) -> None:
        daily = [
            {
                "trades": [
                    {"side": "buy", "fee": 5.0},
                    {"side": "sell", "fee": 10.0, "ret_pct": 5.0, "reason": "take_profit", "hold_days": 2},
                ]
            },
            {
                "trades": [
                    {"side": "sell", "fee": 10.0, "ret_pct": -2.5, "reason": "stop_loss", "hold_days": 1},
                ]
            },
            {
                "trades": [
                    {"side": "sell", "fee": 10.0, "ret_pct": 4.0, "reason": "take_profit", "hold_days": 3},
                ]
            },
        ]
        stats = compute_trade_stats(daily, initial_cash=100_000.0)
        self.assertEqual(stats["closed_trades"], 3)
        self.assertAlmostEqual(stats["win_rate"], 2 / 3, places=4)
        avg_win = (5.0 + 4.0) / 2
        avg_loss = -2.5
        expected = (2 / 3) * avg_win + (1 / 3) * avg_loss
        self.assertAlmostEqual(stats["expectancy_pct"], expected, places=2)
        self.assertAlmostEqual(stats["avg_win"], avg_win, places=2)
        self.assertAlmostEqual(stats["avg_loss"], avg_loss, places=2)
        self.assertTrue(stats["sample_too_small"])
        self.assertEqual(stats["exit_reason_dist"]["take_profit"], 2)
        self.assertEqual(stats["exit_reason_dist"]["stop_loss"], 1)
        self.assertAlmostEqual(stats["fee_ratio_pct"], 35.0 / 100_000 * 100, places=4)


class TestSignalReplayNoSnapshot(unittest.TestCase):
    def test_module_has_no_stock_snapshots_import(self) -> None:
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "server" / "trading" / "signal_replay.py"
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("StockSnapshot", text)
        self.assertNotIn("from server.storage.models import StockSnapshot", text)


class TestSignalReplayProgress(unittest.IsolatedAsyncioTestCase):
    async def test_update_progress(self) -> None:
        from uuid import uuid4

        from server.storage.models import SignalReplayDaily, SignalReplayRun
        from server.trading import signal_replay as sr

        factory = sr.get_session_factory()
        running_id = f"progress-test-{uuid4().hex[:8]}"
        done_id = f"progress-done-{uuid4().hex[:8]}"
        async with factory() as db:
            db.add(
                SignalReplayRun(
                    id=running_id,
                    params={"start": "2026-07-01", "end": "2026-07-10"},
                    status="running",
                    summary={},
                )
            )
            db.add(
                SignalReplayRun(
                    id=done_id,
                    params={},
                    status="done",
                    summary={"annual_return": 0.1},
                )
            )
            await db.commit()

        await sr.update_progress(running_id, done=3, total=10, current_date=date(2026, 7, 3))
        await sr.update_progress(done_id, done=1, total=5, current_date=date(2026, 7, 1))

        await sr.checkpoint_run(
            running_id,
            [
                {
                    "trade_date": "2026-07-01",
                    "equity": 1_000_000.0,
                    "cash": 900_000.0,
                    "positions": [],
                    "trades": [],
                    "skipped_buys": [],
                    "skipped_unaffordable": [],
                    "unfilled_slots": 0,
                    "raw_pool_n": 1,
                    "meta": {},
                    "pool": ["600519"],
                }
            ],
            done=1,
            total=10,
            current_date=date(2026, 7, 1),
        )

        async with factory() as db:
            running = await db.get(SignalReplayRun, running_id)
            finished = await db.get(SignalReplayRun, done_id)
            daily = await db.get(SignalReplayDaily, (running_id, date(2026, 7, 1)))
            assert running is not None and finished is not None
            self.assertEqual(running.summary["progress"]["done"], 1)
            self.assertIsNotNone(daily)
            self.assertEqual(float(daily.equity), 1_000_000.0)
            self.assertNotIn("progress", finished.summary)
            await db.delete(daily)
            await db.delete(running)
            await db.delete(finished)
            await db.commit()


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
            patch("server.trading.signal_replay.build_candidate_pool", return_value=pool),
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

    async def test_rule_based_smoke(self) -> None:
        from server.trading import signal_replay as sr

        days = [date(2026, 7, d) for d in range(1, 23)]
        pool = {
            "items": [
                {"symbol": "600519", "score": 2.0},
                {"symbol": "600036", "score": 1.0},
            ],
            "symbols": ["600519", "600036"],
            "rejected": [],
            "meta": {},
        }

        async def _bundle(*_a, **_k):
            return {}

        closes: dict[str, dict[str, float]] = {"600519": {}, "600036": {}, "000300": {}}
        for d in days:
            key = d.isoformat()
            closes["600519"][key] = 100.0 + (d.day % 5)
            closes["600036"][key] = 50.0
            closes["000300"][key] = 4000.0

        with (
            patch.object(sr, "trading_days_between", return_value=days),
            patch.object(sr, "build_market_bundle_asof", new=AsyncMock(return_value={})),
            patch("server.trading.signal_replay.build_candidate_pool", return_value=pool),
            patch.object(sr, "_load_closes", new=AsyncMock(return_value=closes)),
            patch.object(sr, "persist_signal_replay", new=AsyncMock(return_value="x")),
        ):
            result = await sr.run_signal_replay(
                start=days[0],
                end=days[-1],
                top_k=2,
                initial_cash=1_000_000.0,
                exit_mode="rule_based",
                hold_days_max=3,
                take_profit_pct=5.0,
                stop_loss_pct=2.5,
                max_entries_per_day=2,
                persist=False,
            )
        self.assertEqual(result["params"]["exit_mode"], "rule_based")
        self.assertIn("trade_stats", result["summary"])
        self.assertEqual(len(result["daily"]), len(days))

    async def test_affordable_smoke_with_price_max(self) -> None:
        from server.trading import signal_replay as sr

        days = [date(2026, 7, d) for d in range(1, 23)]
        pool = {
            "items": [
                {"symbol": "600519", "score": 3.0},
                {"symbol": "000001", "score": 2.0},
                {"symbol": "000002", "score": 1.0},
            ],
            "symbols": ["600519", "000001", "000002"],
            "rejected": [],
            "meta": {},
        }

        closes: dict[str, dict[str, float]] = {
            "600519": {},
            "000001": {},
            "000002": {},
            "000300": {},
        }
        for d in days:
            key = d.isoformat()
            closes["600519"][key] = 1480.0
            closes["000001"][key] = 20.0
            closes["000002"][key] = 15.0
            closes["000300"][key] = 4000.0

        with (
            patch.object(sr, "trading_days_between", return_value=days),
            patch.object(sr, "build_market_bundle_asof", new=AsyncMock(return_value={})),
            patch("server.trading.signal_replay.build_candidate_pool", return_value=pool),
            patch.object(sr, "_load_closes", new=AsyncMock(return_value=closes)),
            patch.object(sr, "persist_signal_replay", new=AsyncMock(return_value="x")),
        ):
            result = await sr.run_signal_replay(
                start=days[0],
                end=days[-1],
                top_k=4,
                initial_cash=10_000.0,
                price_max=25.0,
                persist=False,
            )

        buy_count = sum(
            1 for row in result["daily"] for tr in row.get("trades") or [] if tr.get("side") == "buy"
        )
        self.assertGreater(buy_count, 0)
        for row in result["daily"]:
            for skip in row.get("skipped_unaffordable") or []:
                self.assertLessEqual(float(skip["price"]), 25.0)

    async def test_large_cash_compatible_with_affordable_top_rank(self) -> None:
        from server.trading import signal_replay as sr

        t1, t2 = date(2026, 7, 28), date(2026, 7, 29)
        calendar = [t1, t2]
        pool = {"items": [{"symbol": "600519", "score": 1.0}], "symbols": ["600519"], "rejected": [], "meta": {}}

        with (
            patch.object(sr, "trading_days_between", return_value=calendar),
            patch.object(sr, "build_market_bundle_asof", new=AsyncMock(return_value={})),
            patch("server.trading.signal_replay.build_candidate_pool", return_value=pool),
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
                initial_cash=1_000_000.0,
                persist=False,
            )
            r2 = await sr.run_signal_replay(
                start=t1,
                end=t2,
                top_k=1,
                initial_cash=1_000_000.0,
                persist=False,
            )
        self.assertEqual(r1["daily"], r2["daily"])
        self.assertEqual(r1["summary"], r2["summary"])
        self.assertTrue(any(tr["side"] == "buy" for tr in r1["daily"][0]["trades"]))


if __name__ == "__main__":
    unittest.main()
