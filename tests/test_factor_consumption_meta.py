"""Unit tests for factor consumption meta on analysis cards."""

from __future__ import annotations

import unittest

from server.memory.cards import (
    extract_factor_refs_from_evidence,
    extract_factor_tools_from_evidence,
    merge_factor_consumption_meta,
    normalize_evidence,
)


class TestExtractFactorTools(unittest.TestCase):
    def test_from_plugin_source(self) -> None:
        ev = [
            "[plugin.factor_toolkit.rank_by_composite, 2026-07-25] 复合打分 Top20",
            "[plugin.akshare_bridge.query_quote, 2026-07-25] 最新价 100",
        ]
        self.assertEqual(extract_factor_tools_from_evidence(ev), ["rank_by_composite"])

    def test_dedupe_multiple(self) -> None:
        ev = [
            "[plugin.factor_toolkit.list_valid_factors, 2026-07-25] 有效因子 3",
            "[plugin.factor_toolkit.rank_stocks_by_factor, 2026-07-25] TopN",
            "[plugin.factor_toolkit.rank_stocks_by_factor, 2026-07-25] again",
        ]
        tools = extract_factor_tools_from_evidence(ev)
        self.assertEqual(set(tools), {"list_valid_factors", "rank_stocks_by_factor"})
        self.assertEqual(len(tools), 2)

    def test_no_factor_tools(self) -> None:
        ev = ["[plugin.akshare_bridge.query_quote, 2026-07-25] 最新价 100"]
        self.assertEqual(extract_factor_tools_from_evidence(ev), [])


class TestExtractFactorRefs(unittest.TestCase):
    def test_match_known_names(self) -> None:
        ev = [
            "[plugin.factor_toolkit.rank_stocks_by_factor, 2026-07-25] "
            "因子 Momentum_20D Top3：600519"
        ]
        refs = extract_factor_refs_from_evidence(ev, ["Momentum_20D", "Value_PE"])
        self.assertEqual(refs, ["Momentum_20D"])

    def test_no_false_match(self) -> None:
        ev = ["[plugin.factor_toolkit.rank_by_composite, 2026-07-25] 复合打分"]
        refs = extract_factor_refs_from_evidence(ev, ["Momentum_20D"])
        self.assertEqual(refs, [])


class TestMergeFactorConsumptionMeta(unittest.TestCase):
    def test_writes_tools_when_present(self) -> None:
        ev = normalize_evidence(
            [
                {
                    "source": "plugin.factor_toolkit.rank_by_composite",
                    "data_asof": "2026-07-25",
                    "summary": "复合打分含 Momentum_20D",
                }
            ]
        )
        meta = merge_factor_consumption_meta(
            {"kind": "manual"},
            ev,
            factor_names=["Momentum_20D", "Value_PE"],
        )
        self.assertEqual(meta["factor_tools"], ["rank_by_composite"])
        self.assertEqual(meta["factor_refs"], ["Momentum_20D"])
        self.assertEqual(meta["kind"], "manual")

    def test_unchanged_without_factor_evidence(self) -> None:
        ev = ["[plugin.akshare_bridge.query_quote, 2026-07-25] 最新价 100"]
        meta = merge_factor_consumption_meta({"foo": 1}, ev, factor_names=["Momentum_20D"])
        self.assertEqual(meta, {"foo": 1})
        self.assertNotIn("factor_tools", meta)
        self.assertNotIn("factor_refs", meta)


if __name__ == "__main__":
    unittest.main()
