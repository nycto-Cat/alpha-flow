"""Full-range data integrity reconcile: stock_daily + qlib calendars.

Startup flow:
  expected = trade calendar [data_start, today]
  actual   = DISTINCT trade_date / calendars/day.txt
  missing  = expected - actual
  fill recent ≤ RECONCILE_MAX_DAYS holes; report remainder for manual backfill.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from server.config import get_settings
from server.market.stock_daily_backfill import run_backfill, trade_dates_sina
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus, StockDaily

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

SOURCE_STOCK_DAILY = "stock_daily"
SOURCE_QLIB = "qlib_dataset"
CATEGORY_DATASET = "dataset"
GAP_HISTORY_MAX = 60


def _parse_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def default_start_fallback(*, months: int = 3) -> date:
    return date.today() - timedelta(days=30 * max(1, months))


async def stock_daily_min_date() -> date | None:
    factory = get_session_factory()
    async with factory() as db:
        val = (await db.execute(select(func.min(StockDaily.trade_date)))).scalar_one_or_none()
    return val if isinstance(val, date) else None


async def stock_daily_actual_dates(*, start: date, end: date) -> list[date]:
    """SQL-only DISTINCT trade_date in range — seconds-level."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily.trade_date)
                .where(StockDaily.trade_date >= start, StockDaily.trade_date <= end)
                .distinct()
                .order_by(StockDaily.trade_date.asc())
            )
        ).scalars().all()
    return [d for d in rows if isinstance(d, date)]


async def resolve_dataset_start(
    *,
    table_min: date | None = None,
    env_start: str | None = None,
) -> tuple[date, str]:
    """Priority: .env ALPHAFLOW_DATA_START_DATE → MIN(trade_date) → ~3 months."""
    settings = get_settings()
    raw = (env_start if env_start is not None else settings.data_start_date) or ""
    configured = _parse_date(raw.strip()) if raw else None
    if configured is not None:
        return configured, "env"
    if table_min is not None:
        return table_min, "table_min"
    return default_start_fallback(months=3), "fallback_3m"


def fmt_missing_short(dates: list[date], *, limit: int = 12) -> str:
    if not dates:
        return "无"
    parts = [d.strftime("%m-%d") for d in dates[:limit]]
    if len(dates) > limit:
        parts.append(f"…共{len(dates)}天")
    return "/".join(parts)


def read_qlib_calendar_dates(root: Path | None = None) -> list[date]:
    from server.market.qlib_pipeline import qlib_data_root

    base = root
    if base is None:
        try:
            base = qlib_data_root()
        except Exception:  # noqa: BLE001
            return []
    for rel in ("calendars/day.txt", "calendars/days.txt"):
        path = base / rel
        if not path.is_file():
            continue
        out: list[date] = []
        for ln in path.read_text(encoding="utf-8").splitlines():
            s = ln.strip()[:10]
            if not s:
                continue
            try:
                out.append(date.fromisoformat(s))
            except ValueError:
                continue
        return sorted(set(out))
    return []


async def audit_stock_daily(*, end: date | None = None) -> dict[str, Any]:
    """Full-range expected vs actual for stock_daily."""
    end_d = end or date.today()
    table_min = await stock_daily_min_date()
    start_d, start_src = await resolve_dataset_start(table_min=table_min)
    if start_d > end_d:
        start_d = end_d

    expected = trade_dates_sina(start_d, end_d)
    actual = await stock_daily_actual_dates(start=start_d, end=end_d)
    actual_set = set(actual)
    missing = [d for d in expected if d not in actual_set]
    return {
        "dataset": "stock_daily",
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "start_source": start_src,
        "expected": len(expected),
        "actual": len(actual),
        "missing_count": len(missing),
        "missing": [d.isoformat() for d in missing],
        "missing_dates": missing,
        "ok": len(missing) == 0,
        "empty_table": table_min is None,
    }


def audit_qlib(*, end: date | None = None) -> dict[str, Any]:
    """Compare sina trade calendar vs qlib calendars/day.txt in [start, end]."""
    settings = get_settings()
    if end is None:
        try:
            from server.plugins.qlib_bridge import expected_qlib_coverage_date

            end_d = expected_qlib_coverage_date()
        except Exception:  # noqa: BLE001
            end_d = date.today()
    else:
        end_d = end
    cal = read_qlib_calendar_dates()
    table_min = cal[0] if cal else None
    configured = _parse_date((settings.data_start_date or "").strip())
    if configured is not None:
        start_d, start_src = configured, "env"
    elif table_min is not None:
        start_d, start_src = table_min, "qlib_calendar_min"
    else:
        start_d, start_src = default_start_fallback(months=3), "fallback_3m"
    if start_d > end_d:
        start_d = end_d

    try:
        expected = trade_dates_sina(start_d, end_d)
    except Exception as exc:  # noqa: BLE001
        return {
            "dataset": "qlib",
            "ok": False,
            "error": f"trade calendar failed: {exc}",
            "expected": 0,
            "actual": 0,
            "missing_count": 0,
            "missing": [],
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "start_source": start_src,
        }

    if not cal:
        return {
            "dataset": "qlib",
            "ok": False,
            "error": "QLIB_DATA_DIR calendars/day.txt 缺失或为空",
            "expected": len(expected),
            "actual": 0,
            "missing_count": len(expected),
            "missing": [d.isoformat() for d in expected],
            "missing_dates": list(expected),
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "start_source": start_src,
            "hint": "请先执行 scripts/qlib_data_build.py --full",
        }

    cal_set = {d for d in cal if start_d <= d <= end_d}
    missing = [d for d in expected if d not in cal_set]
    # Extra dates inside range are OK; continuity gap is missing expected days
    return {
        "dataset": "qlib",
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "start_source": start_src,
        "expected": len(expected),
        "actual": len(cal_set),
        "missing_count": len(missing),
        "missing": [d.isoformat() for d in missing],
        "missing_dates": missing,
        "ok": len(missing) == 0,
        "calendar_first": cal[0].isoformat() if cal else None,
        "calendar_last": cal[-1].isoformat() if cal else None,
    }


def select_fill_dates(missing: list[date], *, max_days: int) -> tuple[list[date], list[date]]:
    """Return (to_fill, deferred). Prefer most recent holes."""
    if not missing:
        return [], []
    ordered = sorted(missing)
    cap = max(0, int(max_days))
    if cap <= 0 or len(ordered) <= cap:
        return ordered, []
    to_fill = ordered[-cap:]
    deferred = ordered[:-cap]
    return to_fill, deferred


def fill_stock_daily_gaps(
    missing: list[date],
    *,
    max_days: int | None = None,
    universe: str = "all",
    workers: int = 6,
) -> dict[str, Any]:
    settings = get_settings()
    cap = settings.reconcile_max_days if max_days is None else max_days
    to_fill, deferred = select_fill_dates(missing, max_days=cap)
    if not to_fill:
        return {
            "attempted": 0,
            "filled_ok": 0,
            "deferred": [d.isoformat() for d in deferred],
            "backfill": None,
            "manual_hint": None,
        }

    sched_log.info(
        "reconcile fill stock_daily holes=%d deferred=%d range=%s..%s",
        len(to_fill),
        len(deferred),
        to_fill[0],
        to_fill[-1],
    )
    # Use a dedicated checkpoint so startup reconcile doesn't clash with manual runs
    cp = Path(__file__).resolve().parents[2] / "data" / "backfill_stock_daily.reconcile.checkpoint.json"
    result = run_backfill(
        only_dates=to_fill,
        universe=universe,
        workers=workers,
        checkpoint_path=cp,
        reset_checkpoint=True,
        progress_every=200,
    )
    manual = None
    if deferred:
        manual = (
            f"缺口超过上限 {cap} 天，已跳过较早 {len(deferred)} 天；"
            f"请手动执行：uv run --no-sync python scripts/backfill_stock_daily.py "
            f"--start {deferred[0].isoformat()} --end {deferred[-1].isoformat()}"
        )
    return {
        "attempted": len(to_fill),
        "filled_dates": [d.isoformat() for d in to_fill],
        "deferred": [d.isoformat() for d in deferred],
        "backfill": {
            "ok": result.get("ok"),
            "success": result.get("success"),
            "no_data": result.get("no_data"),
            "failed": result.get("failed"),
            "source_counts": result.get("source_counts"),
        },
        "manual_hint": manual,
    }


def fill_qlib_gaps(missing: list[date], *, max_days: int | None = None) -> dict[str, Any]:
    """Best-effort: incremental update for recent holes; large gaps → manual --full."""
    settings = get_settings()
    cap = settings.reconcile_max_days if max_days is None else max_days
    to_fill, deferred = select_fill_dates(missing, max_days=cap)
    if not to_fill:
        return {"attempted": 0, "ok": True, "deferred": [], "manual_hint": None}
    try:
        from server.market.qlib_pipeline import run_update

        lookback = max(5, len(to_fill) + 2)
        result = run_update(universe="all", lookback_days=lookback, workers=6)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "message": str(exc)}
    manual = None
    if deferred or not result.get("ok"):
        manual = (
            "qlib 缺口较大或增量失败时请执行："
            "uv run --no-sync python scripts/qlib_data_build.py --full"
        )
        if deferred:
            manual += f"（另有 {len(deferred)} 个较早交易日未自动修补）"
    return {
        "attempted": len(to_fill),
        "filled_dates": [d.isoformat() for d in to_fill],
        "deferred": [d.isoformat() for d in deferred],
        "update": result,
        "manual_hint": manual,
        "ok": bool(result.get("ok")),
    }


async def _persist_gap_report(source: str, report: dict[str, Any]) -> None:
    """Write gap_history into data_source_status for /freshness 数据集 tab."""
    now = datetime.now(timezone.utc)
    factory = get_session_factory()
    entry = {
        "at": now.isoformat(),
        "expected": report.get("expected"),
        "actual": report.get("actual"),
        "missing_count": report.get("missing_count"),
        "missing": (report.get("missing") or [])[:40],
        "filled": report.get("filled_count"),
        "remaining": report.get("remaining_count"),
        "remaining_dates": (report.get("remaining") or [])[:40],
        "status": report.get("status") or ("fresh" if report.get("ok") else "stale"),
        "summary": report.get("summary"),
        "manual_hint": report.get("manual_hint"),
        "start": report.get("start"),
        "end": report.get("end"),
    }
    async with factory() as db:
        row = await db.get(DataSourceStatus, source)
        detail = dict(row.detail or {}) if row else {}
        hist = list(detail.get("gap_history") or [])
        hist.append(entry)
        detail["gap_history"] = hist[-GAP_HISTORY_MAX:]
        detail["last_reconcile"] = entry
        detail["note"] = entry.get("summary") or detail.get("note")
        status = entry["status"]
        if row is None:
            row = DataSourceStatus(
                source=source,
                category=CATEGORY_DATASET,
                last_success_at=now if status == "fresh" else None,
                last_data_asof=now,
                threshold_min=24 * 60,
                status=status,
                detail=detail,
            )
            db.add(row)
        else:
            row.category = CATEGORY_DATASET
            row.status = status
            row.last_data_asof = now
            if status == "fresh":
                row.last_success_at = now
            row.detail = detail
            row.updated_at = now
        await db.commit()


def build_summary_line(
    *,
    label: str,
    expected: int,
    actual: int,
    missing: list[date],
    filled: int,
    remaining: list[date],
) -> str:
    miss_n = len(missing)
    rem_n = len(remaining)
    line = f"数据完整性（{label}）：应有 {expected} 个交易日，实有 {actual}，缺 {miss_n} 天"
    if miss_n:
        line += f"（{fmt_missing_short(missing)}）"
    if filled or rem_n:
        line += f"，已自动补齐 {filled}/{miss_n}" if miss_n else f"，已自动补齐 {filled}"
        if rem_n:
            line += f"，仍缺 {rem_n} 天（{fmt_missing_short(remaining)}）"
    return line


async def run_startup_reconcile(
    *,
    fill: bool = True,
    universe: str = "all",
    publish: bool = True,
) -> dict[str, Any]:
    """Audit + optional hole-fill for stock_daily and qlib; push proactive report."""
    settings = get_settings()
    max_days = int(settings.reconcile_max_days or 10)

    # --- stock_daily ---
    sd_audit = await audit_stock_daily()
    sd_missing: list[date] = list(sd_audit.get("missing_dates") or [])
    sd_fill: dict[str, Any] = {"attempted": 0, "deferred": []}
    if fill and sd_missing:
        sd_fill = await asyncio.to_thread(
            fill_stock_daily_gaps,
            sd_missing,
            max_days=max_days,
            universe=universe,
        )
        # Re-audit after fill
        sd_after = await audit_stock_daily()
        remaining = list(sd_after.get("missing_dates") or [])
        filled_n = max(0, len(sd_missing) - len(remaining))
        # Count only among attempted set
        attempted_set = {date.fromisoformat(x) for x in (sd_fill.get("filled_dates") or [])}
        still_in_attempt = [d for d in remaining if d in attempted_set]
        filled_n = len(attempted_set) - len(still_in_attempt)
        sd_report = {
            **sd_after,
            "missing_before": len(sd_missing),
            "filled_count": filled_n,
            "remaining": [d.isoformat() for d in remaining],
            "remaining_count": len(remaining),
            "remaining_dates": remaining,
            "fill": sd_fill,
            "manual_hint": sd_fill.get("manual_hint"),
            "status": "fresh" if not remaining else "stale",
            "ok": len(remaining) == 0,
        }
    else:
        remaining = sd_missing
        sd_report = {
            **sd_audit,
            "missing_before": len(sd_missing),
            "filled_count": 0,
            "remaining": [d.isoformat() for d in remaining],
            "remaining_count": len(remaining),
            "remaining_dates": remaining,
            "fill": sd_fill,
            "status": "fresh" if not remaining else "stale",
            "ok": len(remaining) == 0,
        }

    sd_report["summary"] = build_summary_line(
        label="stock_daily",
        expected=int(sd_report.get("expected") or 0),
        actual=int(sd_report.get("actual") or 0),
        missing=sd_missing,
        filled=int(sd_report.get("filled_count") or 0),
        remaining=list(sd_report.get("remaining_dates") or []),
    )
    await _persist_gap_report(SOURCE_STOCK_DAILY, sd_report)

    # --- qlib ---
    q_audit = audit_qlib()
    q_missing: list[date] = list(q_audit.get("missing_dates") or [])
    q_fill: dict[str, Any] = {"attempted": 0}
    if fill and q_missing and not q_audit.get("error"):
        q_fill = await asyncio.to_thread(fill_qlib_gaps, q_missing, max_days=max_days)
        q_after = audit_qlib()
        q_remaining = list(q_after.get("missing_dates") or [])
        attempted_set = {date.fromisoformat(x) for x in (q_fill.get("filled_dates") or [])}
        still = [d for d in q_remaining if d in attempted_set]
        filled_n = len(attempted_set) - len(still)
        q_report = {
            **q_after,
            "missing_before": len(q_missing),
            "filled_count": filled_n,
            "remaining": [d.isoformat() for d in q_remaining],
            "remaining_count": len(q_remaining),
            "remaining_dates": q_remaining,
            "fill": q_fill,
            "manual_hint": q_fill.get("manual_hint"),
            "status": "fresh" if not q_remaining else "stale",
            "ok": len(q_remaining) == 0,
        }
    else:
        q_remaining = q_missing
        q_report = {
            **q_audit,
            "missing_before": len(q_missing),
            "filled_count": 0,
            "remaining": [d.isoformat() for d in q_remaining],
            "remaining_count": len(q_remaining),
            "remaining_dates": q_remaining,
            "fill": q_fill,
            "manual_hint": q_audit.get("hint") or q_fill.get("manual_hint"),
            "status": "fresh" if not q_remaining and not q_audit.get("error") else "stale",
            "ok": len(q_remaining) == 0 and not q_audit.get("error"),
        }
    q_report["summary"] = build_summary_line(
        label="qlib",
        expected=int(q_report.get("expected") or 0),
        actual=int(q_report.get("actual") or 0),
        missing=q_missing,
        filled=int(q_report.get("filled_count") or 0),
        remaining=list(q_report.get("remaining_dates") or []),
    )
    if q_audit.get("error"):
        q_report["summary"] = f"数据完整性（qlib）：{q_audit.get('error')}"
    await _persist_gap_report(SOURCE_QLIB, q_report)

    body_lines = [
        "【数据完整性对账】全区间核对（起始日→今天）",
        sd_report["summary"],
        q_report["summary"],
    ]
    for hint in (sd_report.get("manual_hint"), q_report.get("manual_hint")):
        if hint:
            body_lines.append(f"提示：{hint}")
    body = "\n".join(body_lines)
    overall_ok = bool(sd_report.get("ok") and q_report.get("ok"))

    sched_log.info("reconcile done stock_daily=%s qlib=%s", sd_report.get("summary"), q_report.get("summary"))

    pub: dict[str, Any] | None = None
    if publish:
        try:
            from server.scheduler.publish import publish_proactive

            pub = await publish_proactive(
                job_id="builtin_data_reconcile",
                title="数据完整性对账" if overall_ok else "告警：数据完整性缺口",
                body=body,
                role_id="data_analyst",
                push_mode="timeline_only",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("reconcile publish soft-fail: %s", exc)
            pub = {"ok": False, "error": str(exc)}

    return {
        "ok": overall_ok,
        "body": body,
        "stock_daily": {k: v for k, v in sd_report.items() if k != "missing_dates"},
        "qlib": {k: v for k, v in q_report.items() if k != "missing_dates"},
        "publish": pub,
    }


async def latest_reconcile_reports() -> dict[str, Any]:
    """For /api/freshness/reconcile and dataset tab."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(DataSourceStatus).where(DataSourceStatus.category == CATEGORY_DATASET)
            )
        ).scalars().all()
    items = []
    for r in rows:
        detail = dict(r.detail or {})
        items.append(
            {
                "source": r.source,
                "category": r.category,
                "status": r.status,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                "last_reconcile": detail.get("last_reconcile"),
                "gap_history": list(detail.get("gap_history") or [])[-20:],
                "note": detail.get("note"),
            }
        )
    return {"items": items, "category": CATEGORY_DATASET, "label": "数据集"}
