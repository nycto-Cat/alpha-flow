"""Hard-gate unit tests for auto trading guard."""

from __future__ import annotations

import unittest
from typing import Any

from server.trading.guard import (
    GuardContext,
    ProposedOrder,
    forced_stop_orders,
    guard_order,
    is_limit_down,
    is_limit_up,
)

# >= MIN_RATIONALE_LEN so other gates can be asserted
LONG_R = (
    "池内对比引用得分与资金流，买入逻辑含估值与技术位置，"
    "仓位按目标进度与单票上限配置，失效条件为跌破均线或资金转流出。"
)
assert len(LONG_R) >= 50


def _ctx(**kwargs) -> GuardContext:
    base = GuardContext(
        cash=10000.0,
        total_assets=10000.0,
        max_positions=4,
        max_position_pct=40.0,
        max_daily_orders=4,
        today_order_count=0,
        positions={},
        quotes={
            "600519": {
                "name": "贵州茅台",
                "last": 100.0,
                "prev_close": 100.0,
                "change_pct": 0.0,
                "volume": 1e6,
                "suspended": False,
            },
            "000001": {
                "name": "*ST测试",
                "last": 5.0,
                "prev_close": 5.0,
                "change_pct": 0.0,
                "volume": 1e5,
                "suspended": False,
            },
            "300001": {
                "name": "创业板样例",
                "last": 12.0,
                "prev_close": 10.0,
                "change_pct": 20.0,
                "volume": 1e5,
                "suspended": False,
            },
        },
    )
    for k, v in kwargs.items():
        setattr(base, k, v)
    return base


class TestGuardRules(unittest.TestCase):
    def test_limit_up_blocks_buy(self) -> None:
        ctx = _ctx()
        # 主板 10% limit: prev 10 → up 11
        ctx.quotes["600000"] = {
            "name": "测试涨停",
            "last": 11.0,
            "prev_close": 10.0,
            "change_pct": 10.0,
            "volume": 1e5,
            "suspended": False,
        }
        self.assertTrue(is_limit_up("600000", ctx.quotes["600000"]))
        v = guard_order(
            ProposedOrder(
                symbol="600000",
                side="buy",
                quantity=100,
                rationale=LONG_R,
                price=11.0,
            ),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "limit_up")

    def test_limit_down_blocks_sell(self) -> None:
        ctx = _ctx(
            positions={"600000": {"quantity": 100, "sellable": 100, "cost": 10.0}},
        )
        ctx.quotes["600000"] = {
            "name": "测试跌停",
            "last": 9.0,
            "prev_close": 10.0,
            "change_pct": -10.0,
            "volume": 1e5,
            "suspended": False,
        }
        self.assertTrue(is_limit_down("600000", ctx.quotes["600000"]))
        v = guard_order(
            ProposedOrder(
                symbol="600000",
                side="sell",
                quantity=100,
                rationale=LONG_R,
                price=9.0,
            ),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "limit_down")

    def test_st_banned(self) -> None:
        ctx = _ctx()
        v = guard_order(
            ProposedOrder(symbol="000001", side="buy", quantity=100, rationale=LONG_R, price=5.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "st_banned")

    def test_max_positions(self) -> None:
        ctx = _ctx(
            max_positions=1,
            positions={"600519": {"quantity": 100, "sellable": 100, "cost": 100}},
        )
        v = guard_order(
            ProposedOrder(symbol="600000", side="buy", quantity=100, rationale=LONG_R, price=10.0),
            ctx,
        )
        # need quote for 600000
        ctx.quotes["600000"] = {
            "name": "浦发",
            "last": 10.0,
            "prev_close": 10.0,
            "change_pct": 0,
            "volume": 1,
            "suspended": False,
        }
        v = guard_order(
            ProposedOrder(symbol="600000", side="buy", quantity=100, rationale=LONG_R, price=10.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "max_positions")

    def test_max_position_pct(self) -> None:
        ctx = _ctx(max_position_pct=10.0, total_assets=10000.0, cash=10000.0)
        # 100 * 50 = 5000 → 50% > 10%
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale=LONG_R, price=50.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "max_position_pct")

    def test_daily_order_cap(self) -> None:
        ctx = _ctx(max_daily_orders=1, today_order_count=1)
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale=LONG_R, price=10.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "daily_order_cap")

    def test_daily_order_cap_zero_unlimited(self) -> None:
        ctx = _ctx(max_daily_orders=0, today_order_count=100)
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale=LONG_R, price=10.0),
            ctx,
        )
        self.assertNotEqual(v.code, "daily_order_cap")
        self.assertTrue(v.ok)

    def test_empty_rationale_rejected(self) -> None:
        ctx = _ctx()
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale="  ", price=10.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "empty_rationale")

    def test_rationale_too_short_buy(self) -> None:
        ctx = _ctx()
        short = "短理由凑不够五十字啊啊啊啊啊啊啊啊啊啊啊"  # < 50
        self.assertLess(len(short), 50)
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale=short, price=10.0),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "rationale_too_short")

    def test_rationale_long_enough_passes_length_gate(self) -> None:
        ctx = _ctx()
        ok_r = "x" * 60
        v = guard_order(
            ProposedOrder(symbol="600519", side="buy", quantity=100, rationale=ok_r, price=10.0),
            ctx,
        )
        self.assertNotEqual(v.code, "rationale_too_short")
        self.assertTrue(v.ok)

    def test_hold_short_rationale_ok(self) -> None:
        ctx = _ctx()
        v = guard_order(
            ProposedOrder(symbol="", side="hold", quantity=0, rationale="暂不动作因候选池证据不足"),
            ctx,
        )
        self.assertTrue(v.ok)
        self.assertEqual(v.code, "hold")

    def test_stop_loss_forced(self) -> None:
        ctx = _ctx(
            positions={"600519": {"quantity": 100, "sellable": 100, "cost": 100.0}},
        )
        ctx.quotes["600519"]["last"] = 90.0  # -10% < -8%
        orders = forced_stop_orders(ctx, stop_loss_pct=-8.0, take_profit_pct=15.0)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].side, "sell")
        self.assertTrue(orders[0].forced)
        self.assertEqual(orders[0].source, "stop_loss")

    def test_forced_stop_passes_without_rationale_check_bypass(self) -> None:
        """Forced stop-loss sells pass guard (price below stop but not limit-down)."""
        ctx = _ctx(
            positions={"600519": {"quantity": 100, "sellable": 100, "cost": 100}},
        )
        # -8.5% triggers stop; not at -10% limit-down (which would block sells)
        ctx.quotes["600519"]["last"] = 91.5
        ctx.quotes["600519"]["change_pct"] = -8.5
        order = forced_stop_orders(ctx, stop_loss_pct=-8.0)[0]
        self.assertTrue(order.forced)
        self.assertTrue((order.rationale or "").strip())
        v = guard_order(order, ctx)
        self.assertTrue(v.ok, v.message)

    def test_limit_down_blocks_forced_stop(self) -> None:
        """跌停禁卖 applies even to forced stop-loss."""
        ctx = _ctx(
            positions={"600519": {"quantity": 100, "sellable": 100, "cost": 100}},
        )
        ctx.quotes["600519"]["last"] = 90.0
        ctx.quotes["600519"]["prev_close"] = 100.0
        ctx.quotes["600519"]["change_pct"] = -10.0
        order = forced_stop_orders(ctx, stop_loss_pct=-8.0)[0]
        v = guard_order(order, ctx)
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "limit_down")

    def test_outside_pool_rejected(self) -> None:
        ctx = _ctx(candidate_pool={"600519"})
        v = guard_order(
            ProposedOrder(
                symbol="000002",
                side="buy",
                quantity=100,
                rationale=LONG_R,
                price=10.0,
            ),
            ctx,
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "outside_pool")

    def test_pool_override_requires_long_rationale(self) -> None:
        ctx = _ctx(candidate_pool={"600519"})
        ctx.quotes["000002"] = {
            "name": "池外票",
            "last": 10.0,
            "prev_close": 10.0,
            "change_pct": 0.0,
            "volume": 1e5,
            "suspended": False,
        }
        short = guard_order(
            ProposedOrder(
                symbol="000002",
                side="buy",
                quantity=100,
                rationale="x" * 50,
                price=10.0,
                pool_override=True,
            ),
            ctx,
        )
        self.assertFalse(short.ok)
        self.assertEqual(short.code, "outside_pool")
        long = guard_order(
            ProposedOrder(
                symbol="000002",
                side="buy",
                quantity=100,
                rationale="y" * 201,
                price=10.0,
                pool_override=True,
            ),
            ctx,
        )
        self.assertTrue(long.ok, long.message)
        self.assertTrue(long.order and long.order.pool_override)

    def test_in_pool_buy_ok(self) -> None:
        ctx = _ctx(candidate_pool={"600519"}, cash=50000.0, total_assets=50000.0)
        v = guard_order(
            ProposedOrder(
                symbol="600519",
                side="buy",
                quantity=100,
                rationale=LONG_R,
                price=100.0,
            ),
            ctx,
        )
        self.assertTrue(v.ok, v.message)


class TestCandidatePool(unittest.TestCase):
    def test_intersection_filters_outflow_and_divergence(self) -> None:
        from server.trading.candidate_pool import build_candidate_pool, clamp_quantity_pct

        bundle = {
            "rank_by_composite": {
                "data": {
                    "long": [
                        {"symbol": "600519", "score": 2.0, "rank": 1, "name": "茅台"},
                        {"symbol": "000001", "score": 1.5, "rank": 2, "name": "平安"},
                        {"symbol": "000002", "score": 1.0, "rank": 3, "name": "万科"},
                    ]
                }
            },
            "capital_flow_rank": {
                "data": {
                    "top": [
                        {"scope_key": "600519", "net_inflow": 1e8},
                        {"scope_key": "000002", "net_inflow": 1e7},
                    ],
                    "bottom": [{"scope_key": "000001", "net_inflow": -1e8}],
                }
            },
            "flow_divergence": {
                "data": {
                    "items": [{"symbol": "000002", "direction": "价涨资出"}],
                }
            },
        }
        pool = build_candidate_pool(bundle)
        self.assertEqual(pool["symbols"], ["600519"])
        clamped, was, orig = clamp_quantity_pct(3, min_pct=5, max_pct=40)
        self.assertEqual(clamped, 5.0)
        self.assertTrue(was)
        self.assertEqual(orig, 3.0)
        clamped2, was2, _ = clamp_quantity_pct(50, min_pct=5, max_pct=40)
        self.assertEqual(clamped2, 40.0)
        self.assertTrue(was2)


class TestAutoTradePromptEnrich(unittest.IsolatedAsyncioTestCase):
    async def test_llm_decide_pool_and_pos_lines(self) -> None:
        from unittest.mock import AsyncMock, MagicMock, patch

        from server.trading import auto_trade as at

        captured: dict[str, Any] = {}

        async def _fake_complete(messages, **_kw):  # noqa: ANN001
            captured["messages"] = messages
            return {
                "summary": "观望",
                "actions": [
                    {"symbol": "", "side": "hold", "quantity_pct": 0, "rationale": "空仓观望"}
                ],
            }

        provider = MagicMock()
        provider.complete_json = AsyncMock(side_effect=_fake_complete)

        with (
            patch("server.core.model_provider.ModelProvider", return_value=provider),
            patch(
                "server.research.composite.enrich_prediction_market_fields",
                return_value={
                    "600519": {"name": "贵州茅台", "industry": "白酒"},
                    "_coverage": {"total": 1},
                },
            ),
        ):
            await at.llm_decide(
                {
                    "account": {"cash": 10000, "total_assets": 10000, "cumulative_pnl": 0},
                    "positions": [
                        {
                            "symbol": "600519",
                            "quantity": 100,
                            "sellable": 100,
                            "cost": 1400,
                            "last": 1500,
                        }
                    ],
                    "last_decision": {
                        "trade_date": "2026-07-25",
                        "summary": "试探性建仓",
                        "executed": [
                            {
                                "symbol": "600803",
                                "side": "buy",
                                "quantity": 200,
                                "price": 17.22,
                                "last": 17.5,
                                "pnl_pct": 1.6,
                            }
                        ],
                    },
                },
                {
                    "current_return_pct": 0,
                    "target_return_pct": 10,
                    "time_progress": 0.1,
                    "days_remaining": 20,
                    "daily_return_needed_pct": 0.5,
                },
                {
                    "items": [
                        {
                            "symbol": "000001",
                            "name": "平安银行",
                            "industry": "银行",
                            "score": 0.978,
                            "rank": 1,
                            "latest_close": 11.0,
                            "market_cap": 2e11,
                            "pe": 5.0,
                            "flow_direction": "流入",
                            "net_inflow": 1e8,
                            "support_ma5": 10.5,
                        }
                    ]
                },
            )

        user = captured["messages"][1]["content"]
        system = captured["messages"][0]["content"]
        self.assertIn("industry=银行", user)
        self.assertIn("mcap亿=", user)
        self.assertIn("资金=流入", user)
        self.assertIn("ma5=10.5", user)
        self.assertIn("industry=白酒", user)
        self.assertIn("贵州茅台", user)
        self.assertIn("pnl=+7.1%", user)
        self.assertIn("score=0.978", user)
        self.assertIn("【上次决策回顾】", user)
        self.assertIn("buy 600803 ×200 @17.22", user)
        self.assertIn("现价 17.5", user)
        self.assertIn("不得换算或放大", system)
        self.assertIn("池内对比", user)


class TestAutoTradeGates(unittest.IsolatedAsyncioTestCase):
    async def test_off_hours_skips_without_llm(self) -> None:
        from unittest.mock import AsyncMock, patch

        from server.trading import auto_trade as at

        with (
            patch.object(
                at.acfg,
                "get_auto_config",
                new=AsyncMock(
                    return_value={
                        "enabled": True,
                        "min_interval_minutes": 30,
                        "max_daily_orders": 0,
                    }
                ),
            ),
            patch("server.plugins.akshare_bridge.is_cn_a_session", return_value=False),
            patch.object(at, "collect_market_bundle", new=AsyncMock()) as collect,
            patch.object(at, "llm_decide", new=AsyncMock()) as decide,
        ):
            result = await at.run_auto_trade(force=False)
        self.assertEqual(result.get("skipped"), "off_hours")
        collect.assert_not_called()
        decide.assert_not_called()

    async def test_throttled_within_interval(self) -> None:
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, patch

        from server.trading import auto_trade as at

        last = datetime.now(timezone.utc) - timedelta(minutes=5)
        with (
            patch.object(
                at.acfg,
                "get_auto_config",
                new=AsyncMock(
                    return_value={
                        "enabled": True,
                        "min_interval_minutes": 30,
                        "max_daily_orders": 0,
                    }
                ),
            ),
            patch("server.plugins.akshare_bridge.is_cn_a_session", return_value=True),
            patch.object(at, "_latest_auto_log_created_at", new=AsyncMock(return_value=last)),
            patch.object(at, "collect_market_bundle", new=AsyncMock()) as collect,
            patch.object(at, "llm_decide", new=AsyncMock()) as decide,
        ):
            result = await at.run_auto_trade(force=False)
        self.assertEqual(result.get("skipped"), "throttled")
        self.assertIn("next_after", result)
        collect.assert_not_called()
        decide.assert_not_called()

    async def test_force_skips_session_and_throttle_gates(self) -> None:
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, patch

        from server.trading import auto_trade as at

        last = datetime.now(timezone.utc) - timedelta(minutes=1)
        with (
            patch.object(
                at.acfg,
                "get_auto_config",
                new=AsyncMock(
                    return_value={
                        "enabled": False,
                        "min_interval_minutes": 30,
                        "max_daily_orders": 0,
                        "max_positions": 4,
                        "max_position_pct": 40,
                        "qty_pct_min": 5,
                        "stop_loss_pct": -8,
                        "take_profit_pct": 15,
                        "mechanical_top_k": 4,
                    }
                ),
            ),
            patch("server.plugins.akshare_bridge.is_cn_a_session", return_value=False),
            patch.object(at, "_latest_auto_log_created_at", new=AsyncMock(return_value=last)),
            patch.object(at.te, "ensure_mechanical_account", new=AsyncMock()),
            patch.object(
                at,
                "collect_market_bundle",
                new=AsyncMock(
                    return_value={
                        "account": {"cash": 10000, "total_assets": 10000},
                        "positions": [],
                        "rank_by_composite": {"data": {}},
                        "capital_flow_rank": {"data": {}},
                        "flow_divergence": {"data": {}},
                    }
                ),
            ),
            patch.object(at, "_load_quotes", new=AsyncMock(return_value={})),
            patch(
                "server.trading.mechanical.run_mechanical_rebalance",
                new=AsyncMock(return_value={"executed": [], "top_k": 4}),
            ),
            patch.object(at.te, "list_orders", new=AsyncMock(return_value=[])),
            patch.object(
                at,
                "llm_decide",
                new=AsyncMock(
                    return_value={
                        "summary": "观望",
                        "actions": [
                            {"symbol": "", "side": "hold", "quantity_pct": 0, "rationale": "force观望"}
                        ],
                    }
                ),
            ) as decide,
            patch.object(at.acfg, "maybe_close_round_on_progress", new=AsyncMock(side_effect=lambda c, **_k: c)),
            patch.object(
                at.acfg,
                "progress_snapshot",
                return_value={
                    "current_return_pct": 0,
                    "target_return_pct": 10,
                    "return_progress": 0,
                    "time_progress": 0,
                    "days_remaining": 90,
                },
            ),
            patch.object(at, "_persist_log", new=AsyncMock(return_value="log1")),
            patch.object(at, "_save_decision_card", new=AsyncMock(return_value="card1")),
            patch.object(at, "_load_last_decision", new=AsyncMock(return_value=None)),
        ):
            result = await at.run_auto_trade(force=True)
        self.assertTrue(result.get("ok"))
        self.assertNotIn("skipped", result)
        decide.assert_awaited()

    def test_throttle_helper(self) -> None:
        from datetime import datetime, timedelta, timezone

        from server.trading.auto_trade import _throttle_skip

        now = datetime(2026, 7, 28, 6, 0, tzinfo=timezone.utc)
        last = now - timedelta(minutes=10)
        skipped = _throttle_skip(min_interval_minutes=30, last_at=last, now=now)
        assert skipped is not None
        self.assertEqual(skipped["skipped"], "throttled")
        self.assertIsNone(_throttle_skip(min_interval_minutes=0, last_at=last, now=now))
        self.assertIsNone(
            _throttle_skip(
                min_interval_minutes=30,
                last_at=now - timedelta(minutes=31),
                now=now,
            )
        )


if __name__ == "__main__":
    unittest.main()
