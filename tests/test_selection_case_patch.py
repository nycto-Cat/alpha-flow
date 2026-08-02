"""Selection case PATCH API: merge factor_ids, backtest binding, patch_log audit."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient

from server.research.cases import merge_factor_ids


class MergeFactorIdsTests(unittest.TestCase):
    def test_merge_preserves_order_and_dedupes(self) -> None:
        self.assertEqual(merge_factor_ids(["A"], ["B", "A"]), ["A", "B"])

    def test_merge_empty_incoming(self) -> None:
        self.assertEqual(merge_factor_ids(["A", "B"], []), ["A", "B"])

    def test_merge_skips_blank(self) -> None:
        self.assertEqual(merge_factor_ids(["A"], ["", "  ", "B"]), ["A", "B"])


class PatchCaseApiTests(unittest.IsolatedAsyncioTestCase):
    async def _client(self) -> AsyncClient:
        from server.main import app

        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    def _startup_patches(self):
        return (
            patch("server.main.verify_dependencies_or_raise", new=AsyncMock()),
            patch("server.main.init_all_storage", new=AsyncMock()),
            patch("server.main.start_scheduler", new=AsyncMock()),
            patch(
                "server.trading.replay_process.mark_interrupted_runs",
                new=AsyncMock(return_value=0),
            ),
        )

    async def test_patch_merge_factor_ids(self) -> None:
        case_id = "case-merge-test"
        base = {
            "id": case_id,
            "symbol": "SH600519",
            "stance": "关注",
            "thesis": "logic",
            "evidence_card_ids": ["c1"],
            "factor_ids": ["A"],
            "backtest_id": None,
            "risks": ["r1"],
            "meta": {},
            "completeness": {"layers": {}, "filled": 1, "total": 6, "ratio": 0.16},
            "evidence_cards": [],
            "factors": [{"id": "A", "name": "fa"}],
            "backtest": None,
        }

        async def fake_patch(cid: str, **kwargs):
            merged = merge_factor_ids(["A"], kwargs.get("factor_ids"))
            out = {**base, "factor_ids": merged}
            out["meta"] = {
                "patch_log": [
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "fields": ["factor_ids"],
                        "operator": kwargs.get("operator", "user"),
                    }
                ]
            }
            return out

        p1, p2, p3, p4 = self._startup_patches()
        with p1, p2, p3, p4:
            with patch("server.api.research.case_svc.patch_selection_case", new=AsyncMock(side_effect=fake_patch)):
                async with await self._client() as client:
                    resp = await client.patch(
                        f"/api/research/cases/{case_id}",
                        json={"factor_ids": ["B", "A"]},
                    )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["factor_ids"], ["A", "B"])
        self.assertEqual(len(body["meta"]["patch_log"]), 1)

    async def test_patch_backtest_not_found(self) -> None:
        case_id = "case-bt-miss"
        p1, p2, p3, p4 = self._startup_patches()
        with p1, p2, p3, p4:
            with patch(
                "server.api.research.case_svc.patch_selection_case",
                new=AsyncMock(side_effect=ValueError("backtest not found: x")),
            ):
                async with await self._client() as client:
                    resp = await client.patch(
                        f"/api/research/cases/{case_id}",
                        json={"backtest_id": "missing-bt"},
                    )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("backtest not found", resp.json()["detail"])

    async def test_factor_suggestions_endpoint(self) -> None:
        case_id = "case-suggest"
        p1, p2, p3, p4 = self._startup_patches()
        with p1, p2, p3, p4:
            with patch(
                "server.api.research.case_svc.get_case",
                new=AsyncMock(return_value={"id": case_id, "symbol": "SH600519"}),
            ):
                with patch(
                    "server.api.research.case_svc.factor_suggestions_for_symbol",
                    new=AsyncMock(
                        return_value={
                            "symbol": "600519",
                            "trade_date": "2026-07-28",
                            "reason": None,
                            "by_contribution": [
                                {
                                    "id": "f1",
                                    "name": "mom",
                                    "contribution": 0.12,
                                    "rank_by": "contribution",
                                    "source": "prediction",
                                },
                            ],
                            "by_z": [
                                {
                                    "id": "f2",
                                    "name": "vol",
                                    "z": 1.5,
                                    "rank_by": "z",
                                    "direction": "positive",
                                    "source": "cross_section",
                                },
                            ],
                            "overlap_ids": [],
                        }
                    ),
                ):
                    async with await self._client() as client:
                        resp = await client.get(f"/api/research/cases/{case_id}/factor-suggestions")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["symbol"], "600519")
        self.assertEqual(len(data["by_contribution"]), 1)
        self.assertEqual(len(data["by_z"]), 1)


if __name__ == "__main__":
    unittest.main()
