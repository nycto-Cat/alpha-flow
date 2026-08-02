"""Tests for plugin tool scope enforcement."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from server.core.tool_scopes import (
    check_tool_scope,
    get_tool_scope,
    role_effective_scopes,
    validate_role_tool_scopes,
)
from server.core.tools import run_tool


class TestToolScopes(unittest.TestCase):
    def test_assign_tag_requires_write_db(self) -> None:
        self.assertEqual(get_tool_scope("assign_tag"), "write_db")

    def test_risk_officer_denied_write(self) -> None:
        denied = check_tool_scope("assign_tag", "risk_officer")
        self.assertEqual(denied, "write_db")

    def test_strategy_manager_allowed_write(self) -> None:
        denied = check_tool_scope("assign_tag", "strategy_manager")
        self.assertIsNone(denied)

    def test_quant_researcher_mine_factors(self) -> None:
        scopes = role_effective_scopes("quant_researcher", None)
        self.assertIn("write_db", scopes)
        self.assertIsNone(check_tool_scope("mine_factors", "quant_researcher"))

    def test_startup_validation_warns_overscoped_tool(self) -> None:
        warnings = validate_role_tool_scopes(
            "risk_officer",
            ["assign_tag", "query_quote"],
            [],
        )
        self.assertTrue(any("assign_tag" in w for w in warnings))


class TestRunToolScopeDeny(unittest.TestCase):
    def test_run_tool_denies_without_write_scope(self) -> None:
        result = run_tool("assign_tag", {"symbols": ["600519"], "tag": "t"}, role_id="risk_officer")
        self.assertIn("scope_violation", str(result.data))
        self.assertEqual(result.source, "alphaflow.tools.scope")


class TestScopeViolationPersist(unittest.IsolatedAsyncioTestCase):
    async def test_record_scope_violation_fail_open(self) -> None:
        from server.core.tool_scopes import record_scope_violation

        with patch(
            "server.core.tool_scopes.get_session_factory",
            side_effect=RuntimeError("db"),
        ):
            with patch("server.core.tool_scopes.logger") as log:
                await record_scope_violation(
                    agent="risk_officer",
                    tool="assign_tag",
                    required_scope="write_db",
                    role_scopes=["read_data"],
                )
                log.warning.assert_called()


if __name__ == "__main__":
    unittest.main()
