"""Tests for unified llm_json structured LLM helper."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import BaseModel, Field

from server.core.llm_json import llm_json
from server.core.llm_json_parse import decode_json_payload
from server.core.model_provider import CompletionMetrics


class SampleSchema(BaseModel):
    name: str = Field(min_length=1)
    value: int


def _metrics(text: str) -> CompletionMetrics:
    return CompletionMetrics(
        text=text,
        input_tokens=10,
        output_tokens=5,
        cached_tokens=None,
        estimated=False,
        latency_ms=50,
    )


class TestDecodeJsonPayload(unittest.TestCase):
    def test_full_string_object(self) -> None:
        obj = decode_json_payload('{"name":"a","value":1}')
        self.assertEqual(obj["name"], "a")

    def test_markdown_fenced(self) -> None:
        raw = '```json\n{"name":"b","value":2}\n```'
        obj = decode_json_payload(raw)
        self.assertEqual(obj["value"], 2)

    def test_raw_decode_not_substring_slice(self) -> None:
        raw = 'noise before {"name":"c","value":3} noise after'
        obj = decode_json_payload(raw)
        self.assertEqual(obj["name"], "c")

    def test_invalid_raises(self) -> None:
        with self.assertRaises(ValueError):
            decode_json_payload("not json at all")


class TestLlmJson(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._budget = patch(
            "server.core.llm_budget.llm_budget_gate", new=AsyncMock(return_value=True)
        )
        self._budget.start()

    def tearDown(self) -> None:
        self._budget.stop()

    async def test_valid_json_passes_schema(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(
            return_value=_metrics('{"name":"factor_a","value":42}')
        )
        with patch("server.core.llm_json.record_cost_event", new=AsyncMock()):
            out = await llm_json("prompt", SampleSchema, provider=provider, retries=0)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertEqual(out.name, "factor_a")
        self.assertEqual(out.value, 42)

    async def test_invalid_json_retries_then_none(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(return_value=_metrics("散文没有 JSON"))
        with patch("server.core.llm_json.record_cost_event", new=AsyncMock()):
            with patch("server.core.llm_json.logger") as log:
                out = await llm_json(
                    "prompt",
                    SampleSchema,
                    provider=provider,
                    retries=1,
                    context="test.invalid",
                )
        self.assertIsNone(out)
        self.assertTrue(provider.complete_structured_text.await_count >= 2)
        log.warning.assert_called()

    async def test_schema_validation_failure_retries(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(
            side_effect=[
                _metrics('{"name":"","value":1}'),
                _metrics('{"name":"ok","value":2}'),
            ]
        )
        with patch("server.core.llm_json.record_cost_event", new=AsyncMock()):
            out = await llm_json("prompt", SampleSchema, provider=provider, retries=1)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertEqual(out.name, "ok")

    async def test_llm_unavailable_returns_none(self) -> None:
        from server.core.model_provider import ModelProviderError

        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(
            side_effect=ModelProviderError("connection failed")
        )
        with patch("server.core.llm_json.record_cost_event", new=AsyncMock()):
            out = await llm_json("prompt", SampleSchema, provider=provider, retries=0)
        self.assertIsNone(out)

    async def test_budget_paused_skips_without_call(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(
            return_value=_metrics('{"name":"x","value":1}')
        )
        with patch("server.core.llm_budget.llm_budget_gate", new=AsyncMock(return_value=False)):
            out = await llm_json("prompt", SampleSchema, provider=provider, retries=0)
        self.assertIsNone(out)
        provider.complete_structured_text.assert_not_called()


class TestFactorMiningParseSkip(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_batch_skips_without_crash(self) -> None:
        from server.research.factor_mining import _normalize_llm_item

        item = _normalize_llm_item(
            {"expression": "Mean($close,10)", "hypothesis": "动量", "family": "ma"},
            default_family="ma",
        )
        self.assertIsNotNone(item)
        bad = _normalize_llm_item({"expression": ""}, default_family="ma")
        self.assertIsNone(bad)


if __name__ == "__main__":
    unittest.main()
