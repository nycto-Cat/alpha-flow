"""M3 acceptance: multi-role chain + two veto demos."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Demo tools + fabricate/missing_evidence hooks
os.environ["ALPHAFLOW_DEMO_TOOLS"] = "true"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.config import reload_settings
from server.core.guardrails import check_evidence_chain, check_numbers, run_risk_gate
from server.core.orchestrator import run_orchestrator
from server.core.roles import BUILTIN_ORDER, load_roles
from server.core.stream import EventType
from server.core.tools import query_quote


def test_roles_loaded() -> None:
    reg = load_roles(force=True)
    for rid in BUILTIN_ORDER:
        assert rid in reg.roles, f"missing role {rid}"
        assert reg.roles[rid].system_prompt, f"empty prompt {rid}"
    print(f"PASS: roles loaded ({len(reg.roles)})")


def test_number_guard() -> None:
    tr = query_quote("600519")
    issues = check_numbers("目标价将达 99999.0 元", [tr])
    assert any(i.code == "number_check" for i in issues), issues
    print("PASS: fabricate number intercepted by number_check")


def test_evidence_guard() -> None:
    issues = check_evidence_chain("建议关注该标的", evidence_card_ids=[])
    assert any(i.code == "evidence_chain" for i in issues), issues
    print("PASS: missing evidence chain intercepted")


async def run_chain(demo: str | None) -> list[str]:
    reload_settings()
    types: list[str] = []
    roles_seen: list[str] = []
    risk_decisions: list[str] = []
    async for ev in run_orchestrator(
        "分析一下 600519",
        demo=demo,  # type: ignore[arg-type]
        max_veto_retries=2,
    ):
        types.append(ev.type.value)
        if ev.type == EventType.ROLE_START:
            roles_seen.append(str(ev.payload.get("role")))
        if ev.type == EventType.RISK_GATE:
            risk_decisions.append(str(ev.payload.get("decision")))
            print(f"  risk_gate={ev.payload.get('decision')} reason={ev.payload.get('reason')}")
        if ev.type == EventType.DONE:
            print(f"  done={ev.payload}")
    print(f"  roles={roles_seen}")
    print(f"  sequence_head={' -> '.join(types[:12])} ...")
    return types, roles_seen, risk_decisions  # type: ignore[return-value]


async def main() -> int:
    test_roles_loaded()
    test_number_guard()
    test_evidence_guard()

    print("\n=== full multi-role chain ===")
    types, roles, risks = await run_chain(None)
    need = {
        EventType.SESSION_START.value,
        EventType.PLAN.value,
        EventType.ROLE_START.value,
        EventType.TOOL_CALL.value,
        EventType.TOOL_RESULT.value,
        EventType.RISK_GATE.value,
        EventType.DONE.value,
    }
    missing = need - set(types)
    if missing:
        print("FAIL missing events", missing)
        return 1
    if "strategy_manager" not in roles:
        print("FAIL strategy_manager not seen")
        return 1
    if "data_analyst" not in roles and "technical_analyst" not in roles:
        print("FAIL no expert roles", roles)
        return 1
    if "pass" not in risks:
        print("FAIL expected risk_gate pass on happy path", risks)
        return 1
    if types.count(EventType.DONE.value) < 1:
        print("FAIL missing done")
        return 1
    print("PASS: multi-role orchestrated chain")

    print("\n=== demo fabricate_numbers ===")
    types2, _, risks2 = await run_chain("fabricate_numbers")
    if "veto" not in risks2:
        print("FAIL expected veto on fabricate_numbers", risks2)
        return 1
    print("PASS: fabricate_numbers veto demonstrated")

    print("\n=== demo missing_evidence ===")
    types3, _, risks3 = await run_chain("missing_evidence")
    if "veto" not in risks3:
        print("FAIL expected veto on missing_evidence", risks3)
        return 1
    print("PASS: missing_evidence veto demonstrated")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
