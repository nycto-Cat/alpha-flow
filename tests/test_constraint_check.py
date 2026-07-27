"""User constraint extraction + constraint_check / citation_check gates."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from server.core.guardrails import (
    check_citations,
    check_constraints,
    extract_user_constraints,
    run_risk_gate,
)
from server.core.orchestrator import _capital_flow_default_plan


class TestExtractUserConstraints(unittest.TestCase):
    def test_price_max_variants(self) -> None:
        cases = [
            ("最近有资金流入、股价10块以下的股票", 10.0),
            ("找低于10元的票", 10.0),
            ("股价≤10元", 10.0),
            ("价格 10 元以下", 10.0),
            ("股价小于15元", 15.0),
        ]
        for text, expect in cases:
            got = extract_user_constraints(text).get("price_max")
            self.assertEqual(got, expect, msg=text)

    def test_price_min_and_mcap_pe(self) -> None:
        c = extract_user_constraints("股价大于5元，市值 ≥ 50 亿，PE以下20")
        self.assertEqual(c.get("price_min"), 5.0)
        self.assertEqual(c.get("market_cap_min"), 50.0)
        self.assertEqual(c.get("pe_max"), 20.0)


class _SnapRow:
    def __init__(self, symbol: str, latest: float | None, tmv: float | None, pe: float | None):
        self._t = (symbol, latest, tmv, pe)

    def __iter__(self):
        return iter(self._t)

    def __getitem__(self, i: int):
        return self._t[i]


class _Result:
    def __init__(self, rows: list[_SnapRow]) -> None:
        self._rows = rows

    def all(self) -> list[_SnapRow]:
        return list(self._rows)


def _mock_snap_factory(rows: list[tuple[str, float | None, float | None, float | None]]):
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_Result([_SnapRow(*r) for r in rows]))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return MagicMock(return_value=session)


class TestCheckConstraints(unittest.IsolatedAsyncioTestCase):
    async def test_overpriced_symbol_veto(self) -> None:
        factory = _mock_snap_factory([("002001", 12.35, 1e10, 15.0)])
        with patch("server.storage.db.get_session_factory", return_value=factory):
            issues = await check_constraints(
                "建议关注 002001",
                task_text="股价10块以下的股票",
            )
        self.assertTrue(issues)
        self.assertEqual(issues[0].code, "constraint_check")
        self.assertEqual(issues[0].severity, "veto")
        self.assertIn("12.35", issues[0].message)
        self.assertIn("price_max=10", issues[0].message)

    async def test_compliant_symbol_pass(self) -> None:
        factory = _mock_snap_factory([("002001", 8.2, 1e10, 15.0)])
        with patch("server.storage.db.get_session_factory", return_value=factory):
            issues = await check_constraints(
                "建议关注 002001",
                task_text="股价10块以下的股票",
            )
        self.assertEqual(issues, [])

    async def test_no_constraint_noop(self) -> None:
        with patch("server.storage.db.get_session_factory") as gs:
            issues = await check_constraints("关注 600519", task_text="看看茅台")
        self.assertEqual(issues, [])
        gs.assert_not_called()

    async def test_missing_snapshot_veto(self) -> None:
        factory = _mock_snap_factory([])
        with patch("server.storage.db.get_session_factory", return_value=factory):
            issues = await check_constraints(
                "关注 002999",
                task_text="股价10块以下",
            )
        self.assertTrue(any("无法验证约束" in i.message for i in issues))


class TestCitationStillWired(unittest.IsolatedAsyncioTestCase):
    async def test_fabricated_hex_veto(self) -> None:
        fake = "ffffffffffffffffffffffffffffffff"
        session = AsyncMock()

        class _Scalars:
            def all(self):
                return []

        class _R:
            def scalars(self):
                return _Scalars()

        session.execute = AsyncMock(return_value=_R())
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        factory = MagicMock(return_value=session)
        with (
            patch("server.storage.db.get_session_factory", return_value=factory),
            patch("server.config.get_settings") as gs,
        ):
            settings = MagicMock()
            settings.risk_gate_enabled = True
            settings.number_check_enabled = False
            gs.return_value = settings
            gate = await run_risk_gate(
                f"依据 {fake}",
                tool_results=[],
                skip_llm=True,
                task_text="随便问问",
            )
        self.assertEqual(gate.decision, "veto")
        self.assertTrue(any(i.code == "citation_check" for i in gate.issues))


class TestCapitalFlowStockPlan(unittest.TestCase):
    TASK = "最近有资金流入、股价10块以下、因子挖掘具备上涨可能的股票"

    def test_price_constraint_stock_rank(self) -> None:
        plan = _capital_flow_default_plan(self.TASK)
        self.assertIsNotNone(plan)
        assert plan is not None
        cf = next((s for s in plan if s.tool == "capital_flow_rank"), None)
        self.assertIsNotNone(cf)
        assert cf is not None
        self.assertEqual(cf.arguments.get("scope"), "stock")
        self.assertEqual(cf.arguments.get("price_max"), 10.0)

    def test_composite_starts_with_rank_then_factor(self) -> None:
        from server.core.orchestrator import (
            _default_plan,
            _plan_covers_capital_flow,
            _plan_has_default_single_stock,
        )

        plan = _default_plan(self.TASK)
        self.assertGreaterEqual(len(plan), 3)
        self.assertEqual(plan[0].tool, "capital_flow_rank")
        self.assertEqual(plan[0].arguments.get("scope"), "stock")
        self.assertEqual(plan[0].arguments.get("top_n"), 50)
        self.assertEqual(plan[1].tool, "rank_by_composite")
        self.assertEqual(plan[1].arguments.get("top_n"), 50)
        self.assertIsNone(plan[2].tool)
        self.assertIn("交集", plan[2].title)
        tools = {s.tool for s in plan if s.tool}
        self.assertNotIn("query_quote", tools)
        self.assertNotIn("query_capital_flow", tools)
        self.assertFalse(_plan_has_default_single_stock(plan, self.TASK))
        self.assertTrue(_plan_covers_capital_flow(plan, self.TASK))

    def test_rejects_default_single_stock_plan(self) -> None:
        from server.core.orchestrator import OrchStep, _plan_covers_capital_flow

        bad = [
            OrchStep(
                1,
                "默认查平安",
                "data_analyst",
                "query_capital_flow",
                {"scope": "stock", "key": "000001", "days": 5},
            )
        ]
        self.assertFalse(_plan_covers_capital_flow(bad, self.TASK))


if __name__ == "__main__":
    unittest.main()
