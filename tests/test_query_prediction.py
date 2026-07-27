"""Unit tests for query_prediction / prediction_for_symbol."""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from server.plugins.factor_toolkit import query_prediction
from server.research.prediction_stats import (
    _review_label,
    _side_label,
    prediction_for_symbol,
)


def _pred_card(
    *,
    symbol: str,
    side: str,
    score: float,
    rank: int,
    prediction_date: str,
    target_date: str,
    hit: bool | None = None,
    mean_abs_icir: float = 0.35,
    contribs: list | None = None,
) -> SimpleNamespace:
    view = "看多" if side == "long" else "看空"
    rr = None if hit is None else {"hit": hit, "verdict": "hit" if hit else "miss"}
    return SimpleNamespace(
        id=f"card-{symbol}-{prediction_date}-{side}",
        symbol=symbol,
        view=view,
        confidence=0.62,
        created_at=datetime.fromisoformat(f"{prediction_date}T08:00:00+00:00"),
        review_result=rr,
        meta={
            "kind": "t1_prediction",
            "side": side,
            "score": score,
            "rank": rank,
            "prediction_date": prediction_date,
            "target_date": target_date,
            "mean_abs_icir": mean_abs_icir,
            "contributions": contribs
            or [{"name": "f1", "weight": 0.5}, {"name": "f2", "weight": 0.5}],
        },
    )


class TestPredictionHelpers(unittest.TestCase):
    def test_side_and_review_labels(self) -> None:
        self.assertEqual(_side_label("long"), "看多")
        self.assertEqual(_side_label("short"), "看空")
        self.assertEqual(_review_label({"hit": True}), "命中")
        self.assertEqual(_review_label({"hit": False}), "未中")
        self.assertEqual(_review_label(None), "待回检")


class TestPredictionForSymbol(unittest.IsolatedAsyncioTestCase):
    async def test_with_prediction_cards_returns_side_score_track(self) -> None:
        cards = [
            _pred_card(
                symbol="300750",
                side="long",
                score=1.25,
                rank=3,
                prediction_date="2026-07-24",
                target_date="2026-07-25",
                hit=True,
            ),
            _pred_card(
                symbol="300750",
                side="long",
                score=0.8,
                rank=8,
                prediction_date="2026-07-23",
                target_date="2026-07-24",
                hit=False,
            ),
            _pred_card(
                symbol="600519",
                side="short",
                score=-1.1,
                rank=2,
                prediction_date="2026-07-24",
                target_date="2026-07-25",
                hit=True,
            ),
        ]
        session = MagicMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = cards
        session.execute = AsyncMock(return_value=result)
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        factory = MagicMock(return_value=session)

        with (
            patch("server.research.prediction_stats.get_session_factory", return_value=factory),
            patch(
                "server.research.composite.enrich_prediction_market_fields",
                return_value={},
            ),
        ):
            out = await prediction_for_symbol("300750", days=10)

        self.assertTrue(out["ok"])
        self.assertEqual(out["symbol"], "300750")
        latest = out["latest"]
        assert latest is not None
        self.assertEqual(latest["side"], "long")
        self.assertEqual(latest["side_label"], "看多")
        self.assertEqual(latest["score"], 1.25)
        self.assertEqual(latest["rank"], 3)
        self.assertEqual(latest["factor_count"], 2)
        self.assertEqual(latest["mean_abs_icir"], 0.35)
        self.assertEqual(latest["target_date"], "2026-07-25")
        self.assertGreaterEqual(len(out["history"]), 2)
        self.assertEqual(out["judged"], 2)
        self.assertEqual(out["hits"], 1)
        self.assertAlmostEqual(out["hit_rate"], 0.5)
        self.assertIn("模型预测仅供参考", out["disclaimer"])

    async def test_no_prediction_cards_returns_empty_ok(self) -> None:
        session = MagicMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result)
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        factory = MagicMock(return_value=session)

        with patch("server.research.prediction_stats.get_session_factory", return_value=factory):
            out = await prediction_for_symbol("000001", days=10)

        self.assertTrue(out["ok"])
        self.assertIsNone(out["latest"])
        self.assertEqual(out["history"], [])
        self.assertEqual(out["count"], 0)
        self.assertIn("暂无", out["message"])
        self.assertIn("模型预测仅供参考", out["disclaimer"])


class TestQueryPredictionTool(unittest.TestCase):
    def test_tool_wraps_empty_without_raising(self) -> None:
        empty = {
            "ok": True,
            "symbol": "000001",
            "latest": None,
            "history": [],
            "hit_rate": None,
            "judged": 0,
            "hits": 0,
            "count": 0,
            "message": "标的 000001 暂无 T+1 预测卡片",
            "disclaimer": "模型预测仅供参考，不代表收益承诺。",
        }
        with patch(
            "server.plugins.factor_toolkit._run_async",
            return_value=empty,
        ):
            tr = query_prediction(symbol="000001", days=10)
        self.assertIsNone(tr.data.get("latest"))
        self.assertIn("模型预测仅供参考，不代表收益承诺", tr.summary)
        self.assertEqual(tr.granularity, "daily")

    def test_tool_summary_includes_side_and_disclaimer(self) -> None:
        payload = {
            "ok": True,
            "symbol": "300750",
            "latest": {
                "symbol": "300750",
                "side": "long",
                "side_label": "看多",
                "score": 1.2,
                "rank": 5,
                "target_date": "2026-07-28",
                "prediction_date": "2026-07-27",
            },
            "history": [],
            "hit_rate": 0.6,
            "judged": 5,
            "hits": 3,
            "count": 5,
            "disclaimer": "模型预测仅供参考，不代表收益承诺。",
        }
        with patch("server.plugins.factor_toolkit._run_async", return_value=payload):
            tr = query_prediction(symbol="300750")
        self.assertIn("看多", tr.summary)
        self.assertIn("模型预测仅供参考，不代表收益承诺", tr.summary)
        self.assertEqual(tr.granularity, "daily")


class TestDefaultPlanIncludesPrediction(unittest.TestCase):
    def test_single_stock_plan_has_cf_and_prediction(self) -> None:
        from server.core.orchestrator import _default_plan

        steps = _default_plan("分析一下 300750")
        tools = [s.tool for s in steps]
        self.assertIn("query_capital_flow", tools)
        self.assertIn("query_prediction", tools)
        self.assertLessEqual(len(steps), 6)
        cf = next(s for s in steps if s.tool == "query_capital_flow")
        self.assertEqual(cf.arguments.get("scope"), "stock")
        self.assertEqual(cf.arguments.get("key"), "300750")
        pred = next(s for s in steps if s.tool == "query_prediction")
        self.assertEqual(pred.arguments.get("symbol"), "300750")


if __name__ == "__main__":
    unittest.main()
