"""Tests for LLM cost metering (fail-open, pricing, context labels)."""

from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock, patch

from server.core.llm_cost import (
    CostEventInput,
    compute_cost_yuan,
    estimate_tokens,
    load_price_per_million,
    parse_context_labels,
    record_cost_event,
)


class TestCostHelpers(unittest.TestCase):
    def test_parse_context_factor_mining(self) -> None:
        a, t = parse_context_labels("factor_mining.candidates")
        self.assertEqual(a, "factor_mining")
        self.assertEqual(t, "mining")

    def test_parse_context_consult(self) -> None:
        a, t = parse_context_labels("auto_consult.expert.data_analyst")
        self.assertEqual(a, "consult_data_analyst")
        self.assertEqual(t, "consult")

    def test_estimate_tokens(self) -> None:
        inp, out = estimate_tokens([{"content": "abcd" * 10}], "efgh" * 5)
        self.assertGreater(inp + out, 0)

    def test_load_price_env(self) -> None:
        key = "LLM_PRICE_test-model"
        old = os.environ.get(key)
        os.environ[key] = "2.0:6.0"
        try:
            p = load_price_per_million("test-model")
            assert p is not None
            self.assertEqual(p, (2.0, 6.0))
        finally:
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def test_local_vllm_zero_cost(self) -> None:
        c = compute_cost_yuan(
            model="local",
            provider="local_vllm",
            input_tokens=1000,
            output_tokens=500,
        )
        self.assertEqual(c, 0.0)


class TestRecordCostEventFailOpen(unittest.IsolatedAsyncioTestCase):
    async def test_db_failure_does_not_raise(self) -> None:
        event = CostEventInput(
            agent="test",
            task_type="other",
            model="m",
            provider="api",
            input_tokens=1,
            output_tokens=1,
            cached_tokens=None,
            estimated=False,
            cost_yuan=0.0,
            latency_ms=1,
            status="ok",
        )
        with patch("server.core.llm_cost.get_session_factory", side_effect=RuntimeError("db down")):
            with patch("server.core.llm_cost.logger") as log:
                await record_cost_event(event)
                log.warning.assert_called()


if __name__ == "__main__":
    unittest.main()
