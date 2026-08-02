"""Batch vs single evaluate consistency + mining pipeline helpers."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from server.research.expr_canonical import canonical_hash_short
from server.research.factor_mining import pre_deduplicate_candidates


class PreDedupTests(unittest.TestCase):
    def test_canonical_duplicate_skipped(self) -> None:
        lib_expr = "Mean($close,5)"
        lib_h = canonical_hash_short(lib_expr)
        candidates = [
            {"expression": "Mean($close, 5)", "source": "llm"},
            {"expression": "Std($close,10)", "source": "llm"},
        ]
        survivors, skipped = pre_deduplicate_candidates(
            candidates,
            ban_hashes=set(),
            library_hashes={lib_h},
        )
        self.assertEqual(len(skipped), 1)
        self.assertEqual(len(survivors), 1)
        self.assertEqual(survivors[0]["expression"], "Std($close,10)")


class BatchConsistencyTests(unittest.TestCase):
    def test_batch_matches_single_within_tolerance(self) -> None:
        from server.research.factor_eval_batch import evaluate_expressions_batch
        from server.research.factor_mining import evaluate_expression

        samples = [
            "Mean($close,10)/$close",
            "Std($close,20)/$close",
            "Corr($close,$volume,10)",
            "Delta($close,5)/$close",
            "($close-Ref($close,5))/Ref($close,5)",
        ]
        tol = 1e-6
        batch = evaluate_expressions_batch(samples, verify_single_tolerance=tol)
        for expr in samples:
            single = evaluate_expression(expr, universe="CSI300", horizon=5)
            b = batch.get(expr) or {}
            if not single.get("ok") or not b.get("ok"):
                continue
            for key in ("ic", "icir"):
                sv = single.get(key)
                bv = b.get(key)
                if sv is None or bv is None:
                    continue
                self.assertLessEqual(
                    abs(float(sv) - float(bv)),
                    tol,
                    msg=f"{expr} {key}: single={sv} batch={bv}",
                )


class DegradedDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_degraded_when_qlib_stale(self) -> None:
        from server.research.factor_mining import check_mining_data_health

        with patch(
            "server.research.composite.assert_qlib_fresh_for_prediction",
            return_value=(False, "stale mock", None),
        ):
            out = await check_mining_data_health()
        self.assertTrue(out.get("degraded_data"))


if __name__ == "__main__":
    unittest.main()
