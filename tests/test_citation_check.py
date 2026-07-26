"""citation_check gate: reject fabricated 32-hex card IDs; pass real / no-hex."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from server.core.guardrails import (
    check_citations,
    extract_cited_card_ids,
    run_risk_gate,
)
from server.memory.retriever import extract_injected_card_ids


REAL_ID = "a1b2c3d4e5f6789012345678abcdef01"
FAKE_ID = "ffffffffffffffffffffffffffffffff"


class _Scalars:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids

    def all(self) -> list[str]:
        return list(self._ids)


class _Result:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids

    def scalars(self) -> _Scalars:
        return _Scalars(self._ids)


def _mock_session_factory(existing_ids: list[str]):
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_Result(existing_ids))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    factory = MagicMock(return_value=session)
    return factory


class TestExtractCitedCardIds(unittest.TestCase):
    def test_bare_hex_and_label(self) -> None:
        text = f"见卡片ID:{REAL_ID} 以及旁注 {FAKE_ID}"
        ids = extract_cited_card_ids(text)
        self.assertIn(REAL_ID, ids)
        self.assertIn(FAKE_ID, ids)

    def test_no_hex(self) -> None:
        self.assertEqual(extract_cited_card_ids("仅引用 [cninfo.年报, 2026-04-22]"), [])


class TestExtractInjectedCardIds(unittest.TestCase):
    def test_from_context(self) -> None:
        ctx = (
            "【混合检索上下文】\n"
            f"1. [analysis_card:da, 2026-07-01, 卡片ID:{REAL_ID}] 正文"
        )
        self.assertEqual(extract_injected_card_ids(ctx), [REAL_ID])


class TestCheckCitations(unittest.IsolatedAsyncioTestCase):
    async def test_fabricated_hex_veto(self) -> None:
        factory = _mock_session_factory([])
        with patch("server.storage.db.get_session_factory", return_value=factory):
            issues, verified = await check_citations(f"依据 {FAKE_ID} 看多")
        self.assertEqual(verified, [])
        self.assertTrue(issues)
        self.assertEqual(issues[0].code, "citation_check")
        self.assertEqual(issues[0].severity, "veto")
        self.assertIn(FAKE_ID[:8], issues[0].message)

    async def test_real_card_id_pass(self) -> None:
        factory = _mock_session_factory([REAL_ID])
        with patch("server.storage.db.get_session_factory", return_value=factory):
            issues, verified = await check_citations(f"依据卡片ID:{REAL_ID}")
        self.assertEqual(issues, [])
        self.assertEqual(verified, [REAL_ID])

    async def test_no_hex_noop(self) -> None:
        with patch("server.storage.db.get_session_factory") as gs:
            issues, verified = await check_citations("无卡片引用，仅 [来源, 2026-01-01]")
        self.assertEqual(issues, [])
        self.assertEqual(verified, [])
        gs.assert_not_called()

    async def test_run_risk_gate_wires_citation_check(self) -> None:
        factory = _mock_session_factory([])
        with (
            patch("server.storage.db.get_session_factory", return_value=factory),
            patch("server.config.get_settings") as gs,
        ):
            settings = MagicMock()
            settings.risk_gate_enabled = True
            gs.return_value = settings
            gate = await run_risk_gate(
                f"编造引用 {FAKE_ID}",
                tool_results=[],
                skip_llm=True,
            )
        self.assertEqual(gate.decision, "veto")
        self.assertTrue(any(i.code == "citation_check" for i in gate.issues))


if __name__ == "__main__":
    unittest.main()
