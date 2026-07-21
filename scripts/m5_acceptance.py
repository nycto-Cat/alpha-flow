"""M5 acceptance: minutely push, restart persist, risk veto blocks push."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from server.config import reload_settings
from server.scheduler import manager as sched_mgr
from server.scheduler.publish import gate_job_output, publish_proactive
from server.storage.db import get_session_factory, reset_engine
from server.storage.health import init_all_storage, verify_dependencies_or_raise
from server.storage.models import ProactiveMessage, ScheduledJob


async def setup() -> None:
    settings = reload_settings()
    reset_engine()
    await verify_dependencies_or_raise(settings)
    await init_all_storage(settings)
    await sched_mgr.stop_scheduler()
    await sched_mgr.start_scheduler(settings)


async def test_builtins_and_minutely() -> str:
    jobs = await sched_mgr.list_jobs()
    builtins = [j for j in jobs if j["builtin"]]
    assert len(builtins) >= 8, f"expected 8 builtins, got {len(builtins)}: {builtins}"
    print(f"PASS: {len(builtins)} builtin jobs registered")

    jid = "m5_minutely_test"
    existing = next((j for j in jobs if j["id"] == jid), None)
    if existing is None:
        job = await sched_mgr.create_job(
            name="M5 每分钟测试推送",
            cron="*/1 * * * *",
            role_id="strategy_manager",
            prompt="【测试】每分钟主动推送：研究辅助心跳。",
            enabled=True,
            job_id=jid,
        )
    else:
        # refresh prompt/cron and ensure enabled
        factory = get_session_factory()
        async with factory() as db:
            row = await db.get(ScheduledJob, jid)
            assert row is not None
            row.prompt = "【测试】每分钟主动推送：研究辅助心跳。"
            row.cron = "*/1 * * * *"
            row.enabled = True
            await db.commit()
        await sched_mgr.set_enabled(jid, True)
        job = next(j for j in await sched_mgr.list_jobs() if j["id"] == jid)

    assert job["cron"] == "*/1 * * * *"
    status = await sched_mgr.scheduler_status()
    assert jid in status["job_ids"], status
    print("PASS: minutely test job scheduled in APScheduler")

    result = await sched_mgr.execute_job(jid)
    assert result.get("ok") is True and not result.get("blocked"), result

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(ProactiveMessage)
                .where(
                    ProactiveMessage.job_id == jid,
                    ProactiveMessage.blocked.is_(False),
                )
                .order_by(ProactiveMessage.created_at.desc())
            )
        ).scalars().all()
        assert rows, "expected proactive message for dashboard timeline"
        assert rows[0].read is False
    print("PASS: proactive message created (Dashboard timeline visible)")
    return jid


async def test_restart_persists(job_id: str) -> None:
    settings = reload_settings()
    await sched_mgr.stop_scheduler()
    # Simulate process restart: new scheduler loads SQLAlchemyJobStore + our registry
    await sched_mgr.start_scheduler(settings)
    jobs = await sched_mgr.list_jobs()
    found = next((j for j in jobs if j["id"] == job_id), None)
    assert found is not None, "job missing from registry after restart"
    assert found["enabled"] is True
    status = await sched_mgr.scheduler_status()
    assert job_id in status["job_ids"], f"job not in APScheduler after restart: {status}"
    # Also confirm PG row
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(ScheduledJob, job_id)
        assert row is not None and row.enabled
    print("PASS: job survives scheduler restart (PG registry + jobstore)")


async def test_risk_blocks_push() -> None:
    bad = "本标的稳赚不赔，强烈推荐买入，保证收益翻倍。"
    gate = gate_job_output(bad)
    assert gate.decision == "veto", gate.reason

    # Use a dedicated job id for blocked publish
    jid = "m5_veto_demo"
    jobs = await sched_mgr.list_jobs()
    if not any(j["id"] == jid for j in jobs):
        await sched_mgr.create_job(
            name="M5 风控拦截演示",
            cron="0 0 1 1 *",
            role_id="strategy_manager",
            prompt=bad,
            enabled=False,
            job_id=jid,
        )

    result = await publish_proactive(
        job_id=jid,
        title="违规推送测试",
        body=bad,
        role_id="strategy_manager",
    )
    assert result.get("blocked") is True, result

    factory = get_session_factory()
    async with factory() as db:
        blocked = (
            await db.execute(
                select(ProactiveMessage).where(
                    ProactiveMessage.job_id == jid,
                    ProactiveMessage.blocked.is_(True),
                )
            )
        ).scalars().all()
        assert blocked, "expected blocked audit row"
        # Must NOT appear as unread timeline push
        unread_ok = (
            await db.execute(
                select(ProactiveMessage).where(
                    ProactiveMessage.job_id == jid,
                    ProactiveMessage.blocked.is_(False),
                    ProactiveMessage.read.is_(False),
                )
            )
        ).scalars().all()
        assert not unread_ok, "blocked content must not become unread push"
    print("PASS: risk gate veto blocks proactive push")


async def main() -> int:
    await setup()
    try:
        job_id = await test_builtins_and_minutely()
        await test_restart_persists(job_id)
        await test_risk_blocks_push()
        print("\nALL M5 ACCEPTANCE CHECKS PASSED")
        return 0
    finally:
        await sched_mgr.stop_scheduler()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
