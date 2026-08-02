"""Guardrails: factor mining must skip NULL metrics, never float(None)."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from server.research.factor_mining import _select_best_evaluation, evaluate_expression


class TestMetricGuards(unittest.TestCase):
    def test_select_best_evaluation_skips_null_ic(self) -> None:
        failed = MagicMock(ic=None, icir=None, meta={"status": "failed"})
        good = MagicMock(ic=0.05, icir=0.4, meta={"split": "test"})
        self.assertIs(_select_best_evaluation([failed, good]), good)
        self.assertIsNone(_select_best_evaluation([failed]))

    def test_evaluate_expression_rejects_empty_panel(self) -> None:
        with (
            patch("server.research.factor_mining.validate_expression", return_value={"ok": True}),
            patch("server.research.factor_mining._load_panel", return_value=([], "stub")),
        ):
            out = evaluate_expression("Mean($close,10)", universe="CSI300")
        self.assertFalse(out.get("ok"))
        self.assertIn("valid", str(out.get("error") or "").lower())

    def test_evaluate_expression_rejects_mostly_nan(self) -> None:
        panel = [
            {"date": "2026-01-02", "factor": None, "fwd_ret": 0.01},
            {"date": "2026-01-02", "factor": None, "fwd_ret": 0.02},
            {"date": "2026-01-03", "factor": 1.0, "fwd_ret": 0.01},
        ]
        with patch("server.research.factor_mining._load_panel", return_value=(panel, "stub")):
            out = evaluate_expression("Mean($close,10)", universe="CSI300")
        self.assertFalse(out.get("ok"))


class TestMiningJobPerFactorIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_run_mining_job_continues_after_eval_failure(self) -> None:
        from server.research import factor_mining as fm

        cands = [
            {"expression": "Bad/Expr", "family": "price", "hypothesis": "bad", "source": "template"},
            {"expression": "Mean($close,10)/$close", "family": "ma", "hypothesis": "ok", "source": "template"},
        ]

        async def fake_mine(**_kw):
            return {"candidates": cands, "source": "template", "llm_meta": {}}

        boom = {"ok": False, "error": "boom", "expression": "Bad/Expr", "passed": False}

        with (
            patch.object(fm, "mine_factor_candidates", new=AsyncMock(side_effect=fake_mine)),
            patch.object(
                fm,
                "check_mining_data_health",
                new=AsyncMock(return_value={"degraded_data": False}),
            ),
            patch.object(fm, "_recent_attempted_records", new=AsyncMock(return_value=[])),
            patch.object(fm, "recently_mined_hashes", new=AsyncMock(return_value=set())),
            patch.object(fm, "write_mining_log", new=AsyncMock(return_value="log-id")),
            patch(
                "server.research.factor_vector_cache.load_library_canonical_hashes",
                new=AsyncMock(return_value=set()),
            ),
            patch(
                "server.research.factor_vector_cache.load_valid_library_factors",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "server.research.factor_vector_cache.load_cached_vectors",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "server.research.factor_vector_cache.refresh_vectors_from_panels",
                new=AsyncMock(return_value=0),
            ),
            patch(
                "server.research.factor_eval_batch.load_panels_batch",
                return_value=({}, {}),
            ),
            patch(
                "server.research.factor_eval_batch.evaluate_expressions_batch",
                return_value={
                    "Bad/Expr": boom,
                    cands[1]["expression"]: {
                        "ok": True,
                        "passed": False,
                        "expression": cands[1]["expression"],
                        "ic": 0.01,
                        "icir": 0.1,
                    },
                },
            ),
            patch.object(
                fm,
                "ingest_if_passed",
                new=AsyncMock(
                    side_effect=[
                        {"status": "invalid", "ingested": False},
                        {"status": "rejected", "ingested": False},
                    ]
                ),
            ),
            patch.object(fm, "get_session_factory") as gf,
        ):
            db = AsyncMock()
            exec_result = MagicMock()
            exec_result.scalars.return_value.all.return_value = []
            db.execute = AsyncMock(return_value=exec_result)
            sessionmaker = MagicMock()
            sessionmaker.return_value.__aenter__ = AsyncMock(return_value=db)
            sessionmaker.return_value.__aexit__ = AsyncMock(return_value=False)
            gf.return_value = sessionmaker
            result = await fm.run_mining_job(max_candidates=2, family="price")

        self.assertEqual(result.get("candidates"), 2)
        self.assertEqual(result.get("invalid"), 1)
        self.assertEqual(result.get("rejected"), 1)
        self.assertEqual(len(result.get("details") or []), 2)


if __name__ == "__main__":
    unittest.main()
