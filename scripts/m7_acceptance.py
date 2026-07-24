"""M7 acceptance: SelectionCase / factors / backtests / freshness UI wiring."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from server.config import reload_settings
from server.core.guardrails import (
    check_evidence_chain,
    check_factor_citation,
    run_risk_gate,
)
from server.core.tools import ToolResult
from server.research import backtests as bt_svc
from server.research import cases as case_svc
from server.research import factors as factor_svc
from server.research import freshness as fresh_svc
from server.scheduler.builtin_jobs import job_factor_eval
from server.storage.db import get_session_factory, reset_engine
from server.storage.health import init_all_storage, verify_dependencies_or_raise
from server.storage.models import (
    AnalysisCard,
    BacktestEquity,
    DataSourceStatus,
    FactorEvaluation,
    SelectionCase,
)


async def setup() -> None:
    settings = reload_settings()
    reset_engine()
    await verify_dependencies_or_raise(settings)
    await init_all_storage(settings)


async def test_selection_case_evidence() -> None:
    # Persist a card then create case
    factory = get_session_factory()
    card_id = "m7card" + "a" * 26
    async with factory() as db:
        if await db.get(AnalysisCard, card_id) is None:
            db.add(
                AnalysisCard(
                    id=card_id,
                    symbol="600519",
                    title="600519 研究卡片",
                    view="关注",
                    evidence=["[demo, 2026-07-21] last=1800"],
                    confidence=0.7,
                    created_by="strategy_manager",
                    expires_at=datetime.now(timezone.utc) + timedelta(days=5),
                )
            )
            await db.commit()

    case = await case_svc.create_selection_case(
        symbol="600519",
        stance="关注",
        thesis="基于工具返回行情与指标的研究关注结论。",
        evidence_card_ids=[card_id],
        risks=["研究辅助，不构成投资建议"],
        session_id="m7-session-demo",
    )
    assert case["id"]
    assert case["completeness"]["layers"]["evidence_cards"] is True
    assert case["completeness"]["backtest_status"] == "untested"

    detail = await case_svc.get_case(case["id"])
    assert detail is not None
    assert detail["evidence_cards"]
    assert detail["evidence_cards"][0]["id"] == card_id

    listed = await case_svc.list_cases(symbol="600519")
    assert any(i["id"] == case["id"] for i in listed["items"])
    print("PASS: SelectionCase + evidence chain completeness")


def test_evidence_gate() -> None:
    issues = check_evidence_chain("建议关注该标的", evidence_card_ids=[])
    assert any(i.code == "evidence_chain" for i in issues)
    issues_ok = check_evidence_chain("建议关注该标的", evidence_card_ids=["abc"])
    assert not any(i.code == "evidence_chain" for i in issues_ok)

    issues_f = check_factor_citation("该因子IC与ICIR显示因子有效")
    assert any(i.code == "factor_evaluation" for i in issues_f)
    issues_f_ok = check_factor_citation(
        "该因子IC与ICIR显示因子有效，评估记录: deadbeefcafebabe"
    )
    assert not any(i.code == "factor_evaluation" for i in issues_f_ok)
    print("PASS: evidence_chain gate #3 + factor_evaluation citation")


async def test_factor_eval_job_and_import() -> None:
    result = await job_factor_eval("builtin_factor_eval")
    assert int(result.get("evaluations_written") or 0) >= 1
    factory = get_session_factory()
    async with factory() as db:
        n = len((await db.execute(select(FactorEvaluation))).scalars().all())
        assert n >= 1

    factors = await factor_svc.list_factors()
    assert factors["count"] >= 1
    fid = factors["items"][0]["id"]
    detail = await factor_svc.get_factor(fid)
    assert detail is not None
    assert detail["evaluations"]
    ev = detail["evaluations"][0]
    assert "ic_series" in ev and len(ev["ic_series"]) >= 1
    assert "layer_annual" in ev and len(ev["layer_annual"]) >= 1
    print("PASS: factor_eval job + IC series / layer charts data")


async def test_backtest_import() -> None:
    pkg = await bt_svc.import_backtest_package(
        {
            "name": "M7 验收回测",
            "start_date": "2023-01-01",
            "end_date": "2024-12-31",
            "universe": "CSI300",
            "result": {
                "annual_return": 0.15,
                "sharpe": 1.2,
                "max_drawdown": -0.1,
                "win_rate": 0.55,
                "profit_loss_ratio": 1.3,
                "turnover": 1.8,
                "monthly_returns": {"2024": [0.01] * 12},
            },
            "equity": [
                {"date": "2024-01-02", "equity": 1.0, "drawdown": 0.0},
                {"date": "2024-01-03", "equity": 1.01, "drawdown": 0.0},
            ],
            "trades": [
                {
                    "date": "2024-01-02",
                    "symbol": "SH600519",
                    "side": "buy",
                    "quantity": 100,
                    "price": 1800,
                }
            ],
        }
    )
    assert pkg["id"]
    assert pkg["metrics"]["sharpe"] == 1.2
    assert len(pkg["equity"]) >= 2
    assert len(pkg["trades"]) >= 1
    assert pkg["monthly_returns"]

    factory = get_session_factory()
    async with factory() as db:
        eqs = (
            await db.execute(
                select(BacktestEquity).where(BacktestEquity.backtest_id == pkg["id"])
            )
        ).scalars().all()
        assert len(eqs) >= 2
    print("PASS: backtest import → equity / metrics / monthly / trades")


async def test_freshness_stale_flag() -> None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(DataSourceStatus, "m7_stale_quote")
        stale_asof = datetime.now(timezone.utc) - timedelta(hours=5)
        if row is None:
            db.add(
                DataSourceStatus(
                    source="m7_stale_quote",
                    category="quote",
                    last_success_at=stale_asof,
                    last_data_asof=stale_asof,
                    threshold_min=15,
                    status="stale",
                    detail={"test": True},
                )
            )
        else:
            row.last_data_asof = stale_asof
            row.status = "stale"
            row.threshold_min = 15
        await db.commit()

    status = await fresh_svc.list_source_status()
    assert status["any_stale"] is True
    assert status["warning"] == "数据可能过期"

    # Gate annotates stale warning on pass path — realtime + older than last close
    from server.core.freshness_policy import last_trading_close

    old = ToolResult(
        summary="last=100",
        data={"last": 100},
        source="demo.quote",
        data_asof=last_trading_close() - timedelta(days=3),
        granularity="realtime",
    )
    gate = await run_risk_gate(
        "综合研究结论如下，仅引用工具事实。",
        tool_results=[old],
        evidence_card_ids=["x"],
        skip_llm=True,
    )
    assert gate.decision == "veto"
    assert any(i.code == "freshness" for i in gate.issues)
    print("PASS: stale data → freshness VETO + any_stale status")


async def test_untested_badge_meta() -> None:
    """Selection without backtest → backtest_status untested (UI gray badge)."""
    case = await case_svc.create_selection_case(
        symbol="300750",
        stance="观察",
        thesis="策略类仓位建议需回测；本案例故意无 backtest_id。",
        evidence_card_ids=["m7card" + "a" * 26],
        backtest_id=None,
        risks=["未回测"],
    )
    assert case["completeness"]["backtest_status"] == "untested"
    # Strategy language without backtest_id is vetoed by gate
    issues = check_evidence_chain("给出组合建议与仓位建议", evidence_card_ids=["x"], backtest_id=None)
    assert any(i.code == "evidence_chain" for i in issues)
    print("PASS: untested backtest_status + strategy without backtest veto")


async def main() -> None:
    await setup()
    await test_selection_case_evidence()
    test_evidence_gate()
    await test_factor_eval_job_and_import()
    await test_backtest_import()
    await test_freshness_stale_flag()
    await test_untested_badge_meta()
    # sanity: cases table populated
    factory = get_session_factory()
    async with factory() as db:
        n = len((await db.execute(select(SelectionCase))).scalars().all())
        assert n >= 1
    print("\nALL M7 ACCEPTANCE CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
