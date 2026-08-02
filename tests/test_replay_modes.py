"""Unit tests: replay modes + factor eligibility gates."""

from __future__ import annotations

import unittest
from datetime import date

from server.research.factor_provenance import (
    PROVENANCE_CLASSIC,
    PROVENANCE_MANUAL,
    PROVENANCE_MINED_LLM,
    classify_provenance,
)
from server.research.prediction_replay import (
    APRIORI_SELECTION_BIAS_NOTE,
    _contamination_risk,
    _selection_bias_note,
    factor_created_at_eligible,
    factor_eval_eligible,
    filter_factors_for_day,
    resolve_replay_mode,
)


class ResolveReplayModeTests(unittest.TestCase):
    def test_default_pit(self) -> None:
        self.assertEqual(resolve_replay_mode(), "pit")

    def test_ignore_created_at_is_research(self) -> None:
        self.assertEqual(resolve_replay_mode(ignore_created_at=True), "research")

    def test_explicit_apriori(self) -> None:
        self.assertEqual(resolve_replay_mode(replay_mode="apriori"), "apriori")


class CreatedAtEligibilityTests(unittest.TestCase):
    def _f(self, *, prov: str, created: str) -> dict:
        return {"id": "x", "provenance": prov, "created_at": created, "reverse": False}

    def test_pit_blocks_future_mined(self) -> None:
        f = self._f(prov=PROVENANCE_MINED_LLM, created="2026-01-15T00:00:00+00:00")
        self.assertFalse(factor_created_at_eligible(f, date(2026, 1, 10), "pit"))
        self.assertTrue(factor_created_at_eligible(f, date(2026, 1, 20), "pit"))

    def test_apriori_classic_ignores_created_at(self) -> None:
        f = self._f(prov=PROVENANCE_CLASSIC, created="2026-06-01T00:00:00+00:00")
        self.assertTrue(factor_created_at_eligible(f, date(2025, 10, 1), "apriori"))

    def test_apriori_mined_still_pit_on_created_at(self) -> None:
        f = self._f(prov=PROVENANCE_MINED_LLM, created="2026-01-15T00:00:00+00:00")
        self.assertFalse(factor_created_at_eligible(f, date(2025, 10, 1), "apriori"))

    def test_research_always_true(self) -> None:
        f = self._f(prov=PROVENANCE_MINED_LLM, created="2026-06-01T00:00:00+00:00")
        self.assertTrue(factor_created_at_eligible(f, date(2025, 1, 1), "research"))


class EvalEligibilityTests(unittest.TestCase):
    def test_passes_with_qualifying_eval(self) -> None:
        f = {"id": "a", "reverse": False}
        idx = {
            "a": [
                {"end_date": "2026-07-10", "ic": 0.05, "icir": 0.4, "meta": {}},
            ]
        }
        self.assertTrue(factor_eval_eligible(f, date(2026, 7, 20), idx))

    def test_fails_without_eval(self) -> None:
        f = {"id": "a", "reverse": False}
        self.assertFalse(factor_eval_eligible(f, date(2026, 7, 20), {}))

    def test_future_eval_not_used(self) -> None:
        f = {"id": "a", "reverse": False}
        idx = {
            "a": [
                {"end_date": "2026-07-25", "ic": 0.05, "icir": 0.4, "meta": {}},
            ]
        }
        self.assertFalse(factor_eval_eligible(f, date(2026, 7, 20), idx))

    def test_temporarily_invalid_then_rejoins(self) -> None:
        f = {"id": "a", "reverse": False, "provenance": PROVENANCE_MANUAL, "created_at": "2025-01-01"}
        idx = {
            "a": [
                {"end_date": "2026-07-19", "ic": 0.01, "icir": 0.1, "meta": {}},
                {"end_date": "2026-07-20", "ic": 0.05, "icir": 0.4, "meta": {}},
            ]
        }
        pool = [f]
        before = filter_factors_for_day(
            pool,
            t=date(2026, 7, 21),
            prev_td=date(2026, 7, 20),
            replay_mode="pit",
            eval_index=idx,
        )
        self.assertEqual(len(before), 1)
        blocked = filter_factors_for_day(
            pool,
            t=date(2026, 7, 21),
            prev_td=date(2026, 7, 19),
            replay_mode="pit",
            eval_index=idx,
        )
        self.assertEqual(len(blocked), 0)


class ProvenanceClassifyTests(unittest.TestCase):
    def test_mined_from_hypothesis(self) -> None:
        self.assertEqual(
            classify_provenance(origin="manual", meta={"hypothesis": "momentum idea"}),
            PROVENANCE_MINED_LLM,
        )

    def test_classic_from_origin(self) -> None:
        self.assertEqual(
            classify_provenance(origin="qlib_builtin", meta={}),
            PROVENANCE_CLASSIC,
        )

    def test_manual_default(self) -> None:
        self.assertEqual(
            classify_provenance(origin="manual", meta={"source": "evaluate_factor"}),
            PROVENANCE_MANUAL,
        )


class RiskFlagTests(unittest.TestCase):
    def test_research_contamination(self) -> None:
        self.assertTrue(_contamination_risk({"replay_mode": "research"}))

    def test_apriori_selection_bias(self) -> None:
        note = _selection_bias_note({"replay_mode": "apriori"})
        self.assertIn("classic/manual", note or "")

    def test_pit_clean(self) -> None:
        self.assertFalse(_contamination_risk({"replay_mode": "pit"}))


if __name__ == "__main__":
    unittest.main()
