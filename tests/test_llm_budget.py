"""Tests for LLM monthly budget soft/hard thresholds."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from server.core.llm_budget import (
    PAUSE_REASON_HARD,
    is_llm_paused,
    llm_budget_gate,
    llm_task_budget_skip,
    on_cost_event_recorded,
    resume_llm_budget,
)


class TestLlmBudget(unittest.IsolatedAsyncioTestCase):
    async def test_gate_open_when_not_paused(self) -> None:
        with patch("server.core.llm_budget.is_llm_paused", new=AsyncMock(return_value=False)):
            self.assertTrue(await llm_budget_gate("test"))

    async def test_gate_closed_when_paused(self) -> None:
        with patch("server.core.llm_budget.is_llm_paused", new=AsyncMock(return_value=True)):
            self.assertFalse(await llm_budget_gate("test"))

    async def test_task_skip_payload(self) -> None:
        with patch("server.core.llm_budget.is_llm_paused", new=AsyncMock(return_value=True)):
            skip = await llm_task_budget_skip("job.test")
            assert skip is not None
            self.assertEqual(skip["reason"], "paused_by_budget")

    async def test_hard_limit_pauses(self) -> None:
        state: dict = {}

        async def _save(s: dict) -> None:
            state.clear()
            state.update(s)

        with (
            patch("server.core.llm_budget.month_cost_total_yuan", new=AsyncMock(return_value=150.0)),
            patch("server.core.llm_budget._load_state", new=AsyncMock(return_value={})),
            patch("server.core.llm_budget._save_state", side_effect=_save),
            patch("server.core.llm_budget.get_settings") as gs,
        ):
            gs.return_value.llm_monthly_budget_yuan = 50.0
            gs.return_value.llm_monthly_hard_limit_yuan = 100.0
            gs.return_value.llm_budget_alert_pct = 80
            await on_cost_event_recorded(1.0)
            self.assertTrue(state.get("paused"))
            self.assertEqual(state.get("pause_reason"), PAUSE_REASON_HARD)

    async def test_manual_resume_clears_pause(self) -> None:
        saved: dict = {}

        async def _save(s: dict) -> None:
            saved.clear()
            saved.update(s)

        with (
            patch("server.core.llm_budget._load_state", new=AsyncMock(return_value={"paused": True})),
            patch("server.core.llm_budget._save_state", side_effect=_save),
        ):
            await resume_llm_budget(operator="test")
            self.assertFalse(saved.get("paused"))
            self.assertTrue(saved.get("manual_override"))

    async def test_is_paused_respects_manual_override(self) -> None:
        from server.core.llm_budget import _month_key

        y, m = _month_key()
        with patch(
            "server.core.llm_budget._load_state",
            new=AsyncMock(
                return_value={
                    "month": f"{y}-{m:02d}",
                    "paused": True,
                    "manual_override": True,
                }
            ),
        ):
            self.assertFalse(await is_llm_paused())


if __name__ == "__main__":
    unittest.main()
