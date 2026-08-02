"""Dual-source factor suggestions + max share cap tests."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

from server.research.composite import build_composite_day_context, winsorize_zscore
from server.research.factor_suggestions import (
    _rank_by_z_for_symbol,
    clear_suggestion_cache,
    factor_suggestions_for_symbol,
)
from server.research.factor_weights import (
    apply_max_share_cap,
    normalize_final_weights,
    normalize_final_weights_with_cap,
)


def _fake_ctx(*, trade_day: date) -> dict:
    f1, f2, f3 = "fid_a", "fid_b", "fid_c"
    raw_a = {f"60051{i}": float(i) for i in range(10)}
    raw_b = {f"60051{i}": float(10 - i) for i in range(10)}
    raw_c = {f"60051{i}": float((i % 3) - 1) for i in range(10)}
    za = winsorize_zscore(raw_a) or {}
    zb = winsorize_zscore(raw_b) or {}
    zc = winsorize_zscore(raw_c) or {}
    meta = {
        f1: {"id": f1, "name": "FA", "flip": False, "weight": 0.5},
        f2: {"id": f2, "name": "FB", "flip": False, "weight": 0.3},
        f3: {"id": f3, "name": "FC", "flip": False, "weight": 0.2},
    }
    return {
        "ok": True,
        "score_day": trade_day,
        "meta_by_id": meta,
        "factor_zs": {f1: za, f2: zb, f3: zc},
        "kept": [f1, f2, f3],
    }


class RankByZTests(unittest.TestCase):
    def test_different_symbols_get_different_top_factors(self) -> None:
        ctx = _fake_ctx(trade_day=date(2026, 7, 28))
        day_iso = "2026-07-28"
        id_map = {"FA": "fid_a", "FB": "fid_b", "FC": "fid_c"}
        s0 = _rank_by_z_for_symbol(
            symbol="600510", ctx=ctx, limit=3, trade_date_iso=day_iso, factor_id_by_name=id_map
        )
        s5 = _rank_by_z_for_symbol(
            symbol="600515", ctx=ctx, limit=3, trade_date_iso=day_iso, factor_id_by_name=id_map
        )
        names0 = [x["name"] for x in s0]
        names5 = [x["name"] for x in s5]
        self.assertNotEqual(names0, names5)

    def test_z_matches_composite_signed_z(self) -> None:
        ctx = _fake_ctx(trade_day=date(2026, 7, 28))
        sym = "600512"
        fid = "fid_a"
        raw_z = ctx["factor_zs"][fid][sym]
        signed = raw_z
        ranked = _rank_by_z_for_symbol(
            symbol=sym,
            ctx=ctx,
            limit=3,
            trade_date_iso="2026-07-28",
            factor_id_by_name={"FA": fid},
        )
        fa = next(x for x in ranked if x["name"] == "FA")
        self.assertAlmostEqual(fa["z"], signed, places=6)


class MaxShareCapTests(unittest.TestCase):
    def test_dominant_factor_capped_at_15pct(self) -> None:
        raw = [100.0, 2.0, 1.0, 0.5, 0.5, 0.5, 0.5, 0.5]
        norm = normalize_final_weights_with_cap(raw, max_share=0.15)
        self.assertAlmostEqual(sum(norm), 1.0, places=9)
        self.assertLessEqual(max(norm), 0.15 + 1e-9)
        self.assertGreater(norm[1], 2.0 / sum(raw))

    def test_apply_max_share_redistributes(self) -> None:
        raw = [100.0, 2.0, 1.0, 0.5, 0.5, 0.5, 0.5, 0.5]
        norm = normalize_final_weights(raw)
        capped = apply_max_share_cap(norm, 0.15)
        self.assertAlmostEqual(sum(capped), 1.0, places=9)
        self.assertLessEqual(max(capped), 0.15 + 1e-9)
        self.assertLess(capped[0], norm[0])


class FactorSuggestionsAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        clear_suggestion_cache()

    async def test_by_contribution_from_prediction(self) -> None:
        mock_row = MagicMock()
        mock_row.predict_date = date(2026, 7, 28)
        mock_row.top_factors = [{"name": "RSQR10c", "contribution": 0.8, "value": 1.2}]

        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_row
        mock_db.execute = AsyncMock(return_value=mock_result)

        mock_factor = MagicMock()
        mock_factor.id = "f_rsqr"
        mock_factor_result = MagicMock()
        mock_factor_result.scalar_one_or_none.return_value = mock_factor
        mock_db.execute.side_effect = [mock_result, mock_factor_result]

        mock_ctx = {"ok": False, "reason": "mock_no_cs"}

        with patch("server.research.factor_suggestions.get_session_factory") as gf:
            mock_factory = MagicMock()
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)
            gf.return_value = mock_factory
            with patch(
                "server.research.factor_suggestions.build_composite_day_context",
                return_value=mock_ctx,
            ):
                out = await factor_suggestions_for_symbol("600519", limit=3)

        self.assertEqual(len(out["by_contribution"]), 1)
        self.assertEqual(out["by_contribution"][0]["name"], "RSQR10c")
        self.assertEqual(out["by_contribution"][0]["rank_by"], "contribution")

    async def test_no_prediction_returns_reason(self) -> None:
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        with patch("server.research.factor_suggestions.get_session_factory") as gf:
            mock_factory = MagicMock()
            mock_factory.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            mock_factory.return_value.__aexit__ = AsyncMock(return_value=False)
            gf.return_value = mock_factory
            out = await factor_suggestions_for_symbol("600519")
        self.assertEqual(out["reason"], "no_prediction")
        self.assertEqual(out["by_contribution"], [])
        self.assertEqual(out["by_z"], [])


class NoLookaheadTests(unittest.TestCase):
    def test_cross_section_loader_uses_exact_trade_date(self) -> None:
        """Future-dated panels must not appear when scoring an earlier day."""
        from server.research.factor_cross_section import extract_day_cross_section

        panels = {
            "f1": {
                "2026-07-28": {"600519": 1.0},
                "2026-08-01": {"600519": 999.0},
            }
        }
        cs = extract_day_cross_section(panels, trade_date=date(2026, 7, 28))
        self.assertEqual(cs["f1"]["600519"], 1.0)
        self.assertNotIn("2026-08-01", str(cs))


if __name__ == "__main__":
    unittest.main()
