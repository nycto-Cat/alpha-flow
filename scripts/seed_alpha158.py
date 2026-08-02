"""Seed Qlib Alpha158 factors into the factor library (idempotent)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _sync_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL not configured")
    engine = create_engine(url, pool_pre_ping=True)
    return engine, sessionmaker(engine, expire_on_commit=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed Alpha158 into factors table")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    from server.plugins.registry import get_plugins
    from server.research.alpha158 import check_dataset_fields, extract_alpha158
    from server.storage.models import Factor

    get_plugins(force=True)
    catalog = extract_alpha158()
    print(f"Alpha158 catalog: {len(catalog)} factors")
    assert len(catalog) >= 158, f"expected >=158, got {len(catalog)}"

    field_report = check_dataset_fields()
    print(
        f"dataset fields mode={field_report.get('mode')} "
        f"missing={field_report.get('missing')} detail={field_report.get('detail')}"
    )
    missing_fields = set(field_report.get("missing") or [])

    engine, Session = _sync_session()
    inserted = 0
    skipped_name = 0
    skipped_dup_expr = 0
    pending_data = 0
    pending_list: list[str] = []

    try:
        with Session() as db:
            existing = db.query(Factor).all()
            by_name = {f.name: f for f in existing}
            by_formula = {
                (f.formula or "").strip(): f
                for f in existing
                if (f.formula or "").strip()
            }

            for item in catalog:
                name = item["name"]
                expr = item["expression"]
                if name in by_name:
                    skipped_name += 1
                    continue
                if expr in by_formula:
                    skipped_dup_expr += 1
                    print(f"  skip dup expr {name} == {by_formula[expr].name}")
                    continue

                need = set(item.get("required_fields") or [])
                lack = sorted(need & missing_fields) if missing_fields else []
                # Also flag if expression needs $vwap/$amount and those missing
                status = "unevaluated"
                if lack:
                    status = "待数据"
                    pending_data += 1
                    pending_list.append(f"{name}: 缺 {', '.join(lack)}")

                meta: dict[str, Any] = {
                    "origin": "qlib_builtin",
                    "provenance": "classic",
                    "family": item["family"],
                    "family_label": item["family_label"],
                    "description": item["description"],
                    "windows": item.get("windows") or [],
                    "required_fields": item.get("required_fields") or [],
                    "source": "qlib.contrib.data.loader.Alpha158DL",
                    "pending_fields": lack,
                }
                row = Factor(
                    id=uuid4().hex,
                    name=name,
                    category=item["family"],
                    formula=expr,
                    universe="CSI300",
                    frequency="daily",
                    status=status,
                    origin="qlib_builtin",
                    meta=meta,
                )
                if args.dry_run:
                    print(f"  [dry] would insert {name} status={status}")
                else:
                    db.add(row)
                    by_name[name] = row
                    by_formula[expr] = row
                    inserted += 1
            if not args.dry_run:
                db.commit()
    finally:
        engine.dispose()

    print(
        f"done inserted={inserted} skipped_name={skipped_name} "
        f"skipped_dup_expr={skipped_dup_expr} pending_data={pending_data}"
    )
    if pending_list:
        print("待数据清单（需补 amount/vwap 后重 dump 再评估）:")
        for line in pending_list[:30]:
            print(" -", line)
        if len(pending_list) > 30:
            print(f" - …共 {len(pending_list)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
