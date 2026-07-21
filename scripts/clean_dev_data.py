"""Clear development business data; keep schema and scheduler config.

Usage:
  uv run python scripts/clean_dev_data.py
  uv run python scripts/clean_dev_data.py --yes
  uv run python scripts/clean_dev_data.py --yes --purge-research
"""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text

from server.config import reload_settings
from server.storage import milvus as milvus_mod
from server.storage import neo4j as neo4j_mod

# Always truncate (business runtime data)
CORE_TABLES: list[str] = [
    "chat_messages",
    "chat_sessions",
    "analysis_cards",
    "selection_cases",
    "knowledge_chunks",
    "knowledge_items",
    "ingest_jobs",
    "episodic_memories",
    "proactive_messages",
    "job_run_logs",
    "working_watchlist",
    "working_positions",
    "working_entities",
    "role_growth",
    "data_source_status",
]

# Optional: factors / backtests (manual imports)
RESEARCH_TABLES: list[str] = [
    "factor_evaluations",
    "factors",
    "backtest_trades",
    "backtest_equity",
    "backtest_results",
    "backtests",
]

KEEP_TABLES: list[str] = [
    "scheduled_jobs",
    "apscheduler_jobs",
]


def _sync_url(async_url: str) -> str:
    return (
        async_url.replace("postgresql+asyncpg://", "postgresql+psycopg://")
        .replace("postgres+asyncpg://", "postgresql+psycopg://")
    )


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name=:n"
        ),
        {"n": name},
    ).fetchone()
    return row is not None


def _count(conn, name: str) -> int | None:
    if not _table_exists(conn, name):
        return None
    return int(conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar() or 0)


def _print_counts(conn, tables: list[str], title: str) -> dict[str, int]:
    print(f"\n=== {title} ===")
    counts: dict[str, int] = {}
    for t in tables:
        n = _count(conn, t)
        if n is None:
            print(f"  {t}: (missing)")
            continue
        counts[t] = n
        print(f"  {t}: {n} rows")
    return counts


def _archive_logs(log_dir: Path) -> Path | None:
    if not log_dir.exists():
        print(f"\nLogs: {log_dir} does not exist — skip")
        return None
    files = [p for p in log_dir.iterdir() if p.is_file()]
    if not files:
        print("\nLogs: no files to archive")
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = log_dir / f"archive-{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.move(str(f), str(dest / f.name))
    print(f"\nLogs: archived {len(files)} file(s) → {dest}")
    return dest


def _neo4j_count() -> int:
    driver = neo4j_mod.get_neo4j_driver()
    with driver.session() as session:
        rec = session.run("MATCH (n) RETURN count(n) AS c").single()
        return int(rec["c"]) if rec else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Clean AlphaFlow development business data")
    parser.add_argument("--yes", action="store_true", help="Skip YES confirmation")
    parser.add_argument(
        "--purge-research",
        action="store_true",
        help="Also truncate factors / backtests (and related) tables",
    )
    parser.add_argument(
        "--keep-research",
        action="store_true",
        help="Keep factors / backtests even if interactive would ask",
    )
    args = parser.parse_args(argv)

    settings = reload_settings()
    settings.validate_storage_config()

    engine = create_engine(_sync_url(settings.database_url), pool_pre_ping=True)

    with engine.connect() as conn:
        core_counts = _print_counts(conn, CORE_TABLES, "Will TRUNCATE (core business)")
        research_counts = _print_counts(conn, RESEARCH_TABLES, "Research tables (optional)")
        keep_counts = _print_counts(conn, KEEP_TABLES, "Will KEEP (scheduler config)")
        total_core = sum(core_counts.values())
        total_research = sum(research_counts.values())

    print("\nAlso will:")
    print(f"  Milvus: drop + recreate collection `{settings.milvus_collection}`")
    print("  Neo4j: MATCH (n) DETACH DELETE n (constraints kept)")
    print("  Logs: move data/logs/* → data/logs/archive-<timestamp>/")

    # Decide research purge
    purge_research = False
    if args.purge_research and args.keep_research:
        print("ERROR: pass only one of --purge-research / --keep-research", file=sys.stderr)
        return 2
    if args.purge_research:
        purge_research = True
    elif args.keep_research:
        purge_research = False
    elif total_research > 0:
        if args.yes:
            # Non-interactive default: keep manually imported research data
            print(
                f"\nNote: factors/backtests have {total_research} rows — "
                "keeping them (pass --purge-research to wipe)."
            )
            purge_research = False
        else:
            ans = input(
                f"\nfactors/backtests 共 {total_research} 行（可能含手动导入）。"
                "保留这些研究数据？[Y/n] "
            ).strip()
            purge_research = ans.lower() in {"n", "no"}
    else:
        purge_research = False

    tables_to_wipe = list(CORE_TABLES)
    if purge_research:
        tables_to_wipe.extend(RESEARCH_TABLES)
        print("\nResearch tables: WILL TRUNCATE")
    else:
        print("\nResearch tables: KEEP")

    if not args.yes:
        print("\n即将清空以上业务数据（表结构与 scheduled_jobs / apscheduler_jobs 保留）。")
        confirm = input('输入 YES 确认执行：').strip()
        if confirm != "YES":
            print("已取消。")
            return 1

    # --- PostgreSQL ---
    existing = []
    with engine.begin() as conn:
        for t in tables_to_wipe:
            if _table_exists(conn, t):
                existing.append(t)
        if existing:
            # One CASCADE truncate; quote identifiers
            joined = ", ".join(f'"{t}"' for t in existing)
            conn.execute(text(f"TRUNCATE {joined} RESTART IDENTITY CASCADE"))
            print(f"\nPostgreSQL: TRUNCATE {len(existing)} table(s) CASCADE OK")
        else:
            print("\nPostgreSQL: no matching tables to truncate")

    # --- Milvus ---
    milvus_mod.reset_milvus_client()
    milvus_mod.recreate_collection(settings)
    print(f"Milvus: collection `{settings.milvus_collection}` recreated")

    # --- Neo4j ---
    before_nodes = _neo4j_count()
    driver = neo4j_mod.get_neo4j_driver(settings)
    with driver.session() as session:
        session.run("MATCH (n) DETACH DELETE n")
    after_nodes = _neo4j_count()
    print(f"Neo4j: deleted nodes (before={before_nodes}, after={after_nodes})")

    # --- Logs ---
    _archive_logs(ROOT / "data" / "logs")

    # --- Verify remaining ---
    with engine.connect() as conn:
        print("\n=== Post-clean verification (row counts) ===")
        for t in CORE_TABLES + (RESEARCH_TABLES if purge_research else []):
            n = _count(conn, t)
            if n is None:
                print(f"  {t}: (missing)")
            else:
                mark = "OK" if n == 0 else "WARN non-zero"
                print(f"  {t}: {n}  [{mark}]")
        if not purge_research:
            for t in RESEARCH_TABLES:
                n = _count(conn, t)
                if n is not None:
                    print(f"  {t}: {n}  [kept]")
        for t in KEEP_TABLES:
            n = _count(conn, t)
            if n is not None:
                print(f"  {t}: {n}  [kept]")
        print(f"  neo4j_nodes: {after_nodes}  [{'OK' if after_nodes == 0 else 'WARN'}]")
        # milvus: collection exists empty — list entities if possible
        try:
            client = milvus_mod.get_milvus_client(settings)
            coll = settings.milvus_collection
            has = client.has_collection(collection_name=coll)
            print(f"  milvus_collection `{coll}`: {'exists' if has else 'MISSING'}")
        except Exception as exc:  # noqa: BLE001
            print(f"  milvus: check failed ({exc})")

    print("\nDone. Prefer restarting AlphaFlow if the API was running during clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
