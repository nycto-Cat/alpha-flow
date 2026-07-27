"""Tests for origin multi-filter + Alt factor display_name."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from server.research.factors import (
    _factor_display_name,
    _origin_filter_values,
    factor_to_dict,
)


class TestOriginFilterValues(unittest.TestCase):
    def test_all_and_empty(self) -> None:
        self.assertIsNone(_origin_filter_values(None))
        self.assertIsNone(_origin_filter_values(""))
        self.assertIsNone(_origin_filter_values("all"))
        self.assertIsNone(_origin_filter_values("*"))

    def test_single(self) -> None:
        self.assertEqual(_origin_filter_values("alt_data"), ["alt_data"])
        self.assertEqual(_origin_filter_values("auto_mined"), ["auto_mined"])

    def test_multi(self) -> None:
        self.assertEqual(
            _origin_filter_values("auto_mined,llm_mined,alt_data"),
            ["auto_mined", "llm_mined", "alt_data"],
        )
        self.assertEqual(
            _origin_filter_values(" auto_mined , llm_mined "),
            ["auto_mined", "llm_mined"],
        )


class TestFactorDisplayName(unittest.TestCase):
    def test_alt_expression(self) -> None:
        self.assertEqual(
            _factor_display_name(
                name="alt_flow_price_corr_a1b2c3d4",
                origin="alt_data",
                formula="Alt.FlowPriceCorr(5)",
            ),
            "Alt.FlowPriceCorr(5)",
        )

    def test_alt_origin_non_alt_formula_keeps_name(self) -> None:
        self.assertEqual(
            _factor_display_name(
                name="alt_weird",
                origin="alt_data",
                formula="Ref($close, 1)",
            ),
            "alt_weird",
        )

    def test_non_alt_origin(self) -> None:
        self.assertEqual(
            _factor_display_name(name="BETA20", origin="qlib_builtin", formula="Slope($close, 20)/$close"),
            "BETA20",
        )

    def test_factor_to_dict_includes_display_name(self) -> None:
        row = SimpleNamespace(
            id="fid1",
            name="alt_flow_price_corr_deadbeef",
            category="flow_price_corr",
            formula="Alt.FlowPriceCorr(5)",
            universe="csi300",
            frequency="day",
            status="valid",
            origin="alt_data",
            meta={"family": "flow_price_corr", "description": "test"},
            created_at=None,
            updated_at=None,
        )
        d = factor_to_dict(row)
        self.assertEqual(d["name"], "alt_flow_price_corr_deadbeef")
        self.assertEqual(d["display_name"], "Alt.FlowPriceCorr(5)")
        self.assertEqual(d["origin"], "alt_data")

    def test_factor_to_dict_manual_display_equals_name(self) -> None:
        row = SimpleNamespace(
            id="fid2",
            name="MyFactor",
            category="manual",
            formula="Rank($close)",
            universe="csi300",
            frequency="day",
            status="unevaluated",
            origin="manual",
            meta={},
            created_at=None,
            updated_at=None,
        )
        d = factor_to_dict(row)
        self.assertEqual(d["display_name"], "MyFactor")
        self.assertEqual(d["name"], "MyFactor")


if __name__ == "__main__":
    unittest.main()
