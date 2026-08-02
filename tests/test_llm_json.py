"""Tests for unified llm_json structured LLM helper."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import BaseModel, Field

from server.core.llm_json import llm_json
from server.core.llm_json_parse import decode_json_payload


class SampleSchema(BaseModel):
    name: str = Field(min_length=1)
    value: int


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
    async def test_valid_json_passes_schema(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(
            return_value='{"name":"factor_a","value":42}'
        )
        out = await llm_json("prompt", SampleSchema, provider=provider, retries=0)
        self.assertIsNotNone(out)
        assert out is not None
        self.assertEqual(out.name, "factor_a")
        self.assertEqual(out.value, 42)

    async def test_invalid_json_retries_then_none(self) -> None:
        provider = MagicMock()
        provider.complete_structured_text = AsyncMock(return_value="散文没有 JSON")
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
            side_effect=['{"name":"","value":1}', '{"name":"ok","value":2}']
        )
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
        out = await llm_json("prompt", SampleSchema, provider=provider, retries=0)
        self.assertIsNone(out)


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
