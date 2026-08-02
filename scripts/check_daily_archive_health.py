#!/usr/bin/env python3
"""Diagnose stock_daily archive health (read-only; writes markdown report).

Checks:
  - Last N trading days row counts vs CSI300 scale
  - Per-symbol continuity gaps > 3 sessions (Top 50)
  - source distribution (non-akshare prefix → alert)
  - job_run_logs for close_snapshot on sparse days
  - Symbol probe (default 600519 茅台) July continuity

Usage:
  uv run python scripts/check_daily_archive_health.py
  uv run python scripts/check_daily_archive_health.py --days 60 --out docs/reports/daily_archive_health.md
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CSI300_EXPECTED_MIN = 250
CSI300_EXPECTED_TYPICAL = 300
GAP_THRESHOLD_DAYS = 3
CLOSE_SNAPSHOT_JOB = "builtin_close_snapshot"


def _sync_url() -> str:
    from server.config import get_settings

    raw = get_settings().database_url or ""
    if "+asyncpg" in raw:
        return raw.replace("+asyncpg", "+psycopg")
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+psycopg://", 1)
    return raw


def _load_trade_days(session, limit: int) -> list[date]:
    from sqlalchemy import text

    rows = session.execute(
        text(
            """
            SELECT DISTINCT trade_date
            FROM stock_daily
            ORDER BY trade_date DESC
            LIMIT :lim
            """
        ),
        {"lim": limit},
    ).fetchall()
    return [r[0] for r in rows]


def _daily_counts(session, days: list[date]) -> dict[str, int]:
    from sqlalchemy import text

    if not days:
        return {}
    rows = session.execute(
        text(
            """
            SELECT trade_date::text, COUNT(*)::int
            FROM stock_daily
            WHERE trade_date = ANY(:days)
            GROUP BY trade_date
            """
        ),
        {"days": days},
    ).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


def _csi300_expected(session) -> int:
    try:
        from server.market.qlib_benchmark import ensure_csi300_instruments

        info = ensure_csi300_instruments()
        codes = info.get("instruments") or info.get("codes") or []
        if codes:
            return len(codes)
    except Exception:  # noqa: BLE001
        pass
    return CSI300_EXPECTED_TYPICAL


def _source_distribution(session, since: date) -> list[tuple[str, int]]:
    from sqlalchemy import text

    rows = session.execute(
        text(
            """
            SELECT source, COUNT(*)::int AS n
            FROM stock_daily
            WHERE trade_date >= :since
            GROUP BY source
            ORDER BY n DESC
            """
        ),
        {"since": since},
    ).fetchall()
    return [(str(r[0]), int(r[1])) for r in rows]


def _symbol_dates(session, symbol: str, start: date, end: date) -> list[date]:
    from sqlalchemy import text

    rows = session.execute(
        text(
            """
            SELECT trade_date
            FROM stock_daily
            WHERE symbol = :sym AND trade_date BETWEEN :start AND :end
            ORDER BY trade_date
            """
        ),
        {"sym": symbol, "start": start, "end": end},
    ).fetchall()
    return [r[0] for r in rows]


def _gap_analysis(session, trade_days: list[date], top_n: int = 50) -> list[dict[str, Any]]:
    """Find (symbol, gap_start, gap_end, gap_sessions) where gap > GAP_THRESHOLD_DAYS."""
    from sqlalchemy import text

    if len(trade_days) < 2:
        return []
    window_start, window_end = min(trade_days), max(trade_days)
    # Sample symbols with any row in window (limit for runtime)
    sym_rows = session.execute(
        text(
            """
            SELECT DISTINCT symbol
            FROM stock_daily
            WHERE trade_date BETWEEN :start AND :end
            LIMIT 8000
            """
        ),
        {"start": window_start, "end": window_end},
    ).fetchall()
    symbols = [str(r[0]) for r in sym_rows]
    trade_index = {d: i for i, d in enumerate(sorted(trade_days))}
    sorted_days = sorted(trade_days)
    gaps: list[dict[str, Any]] = []

    for sym in symbols:
        dates = _symbol_dates(session, sym, window_start, window_end)
        if len(dates) < 2:
            continue
        for i in range(1, len(dates)):
            prev_d, cur_d = dates[i - 1], dates[i]
            prev_i = trade_index.get(prev_d)
            cur_i = trade_index.get(cur_d)
            if prev_i is None or cur_i is None:
                continue
            missing = cur_i - prev_i - 1
            if missing > GAP_THRESHOLD_DAYS:
                gaps.append(
                    {
                        "symbol": sym,
                        "gap_start": prev_d.isoformat(),
                        "gap_end": cur_d.isoformat(),
                        "missing_sessions": missing,
                    }
                )
    gaps.sort(key=lambda g: g["missing_sessions"], reverse=True)
    return gaps[:top_n]


def _job_logs_for_days(session, days: list[str]) -> dict[str, list[dict[str, Any]]]:
    from sqlalchemy import text

    if not days:
        return {}
    start_d = min(days)
    end_d = max(days)
    rows = session.execute(
        text(
            """
            SELECT job_id, status, message, detail, created_at
            FROM job_run_logs
            WHERE job_id = :jid
              AND created_at::date >= CAST(:start_d AS date)
              AND created_at::date <= CAST(:end_d AS date)
            ORDER BY created_at
            """
        ),
        {"jid": CLOSE_SNAPSHOT_JOB, "start_d": start_d, "end_d": end_d},
    ).fetchall()
    day_set = set(days)
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if not r[4]:
            continue
        dkey = r[4].date().isoformat()
        if dkey not in day_set:
            continue
        out.setdefault(dkey, []).append(
            {
                "status": str(r[1]),
                "message": str(r[2])[:300],
                "detail": r[3] if isinstance(r[3], dict) else {},
                "created_at": r[4].isoformat(),
            }
        )
    return out


def _classify_sparse_day(
    day: str,
    row_count: int,
    expected: int,
    job_logs: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return (category, evidence)."""
    ratio = row_count / expected if expected else 0
    if row_count >= expected * 0.85:
        return "ok", f"rows={row_count} ~ expected"

    if not job_logs:
        return "job_not_run", f"无 {CLOSE_SNAPSHOT_JOB} 当日执行记录；stock_daily 仅 {row_count} 行"

    failed = [lg for lg in job_logs if lg.get("status") not in ("ok", "success", "completed")]
    skipped = [lg for lg in job_logs if "skip" in str(lg.get("message") or "").lower() or "错峰" in str(lg.get("message") or "")]
    if failed:
        return "job_failed", f"归档任务失败/异常：{failed[0].get('message', '')[:200]}"
    if skipped:
        return "job_skipped", f"归档任务被跳过/错峰：{skipped[0].get('message', '')[:200]}"

    ok_logs = [lg for lg in job_logs if lg.get("status") in ("ok", "success", "completed")]
    if ok_logs and row_count < expected * 0.5:
        return "source_no_data", (
            f"任务记录 success 但 stock_daily 仅 {row_count} 行（预期 ~{expected}）；"
            "可能数据源当日无全量或写入部分失败"
        )
    if ok_logs:
        return "partial_archive", f"任务 success 但行数偏低 {row_count}/{expected}"

    return "unknown", f"rows={row_count}, logs={len(job_logs)}"


def _probe_symbol_report(session, symbol: str, year: int, month: int) -> dict[str, Any]:
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    dates = _symbol_dates(session, symbol, start, end)
    rows = session.execute(
        __import__("sqlalchemy").text(
            """
            SELECT trade_date::text, source, close
            FROM stock_daily
            WHERE symbol = :sym AND trade_date BETWEEN :start AND :end
            ORDER BY trade_date
            """
        ),
        {"sym": symbol, "start": start, "end": end},
    ).fetchall()
    return {
        "symbol": symbol,
        "period": f"{start.isoformat()}..{end.isoformat()}",
        "row_count": len(dates),
        "dates": [d.isoformat() for d in dates],
        "rows": [{"date": r[0], "source": r[1], "close": r[2]} for r in rows],
    }


def build_report(*, trading_days: int = 60, probe_symbol: str = "600519") -> str:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    url = _sync_url()
    if not url:
        raise RuntimeError("ALPHAFLOW_DATABASE_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(timezone.utc).isoformat()

    with Session() as session:
        trade_days = _load_trade_days(session, trading_days)
        counts = _daily_counts(session, trade_days)
        expected = _csi300_expected(session)
        since = min(trade_days) if trade_days else date.today() - timedelta(days=90)
        sources = _source_distribution(session, since)
        gaps = _gap_analysis(session, trade_days)
        sparse_days: list[dict[str, Any]] = []
        for d in sorted(trade_days):
            dkey = d.isoformat()
            n = counts.get(dkey, 0)
            if n < expected * 0.85:
                sparse_days.append({"date": dkey, "rows": n, "expected": expected})

        sparse_day_strs = [s["date"] for s in sparse_days]
        job_by_day = _job_logs_for_days(session, sparse_day_strs)

        classified: list[dict[str, Any]] = []
        for s in sparse_days:
            cat, evidence = _classify_sparse_day(
                s["date"], s["rows"], s["expected"], job_by_day.get(s["date"], [])
            )
            classified.append({**s, "category": cat, "evidence": evidence})

        maotai_july = _probe_symbol_report(session, probe_symbol, 2025, 7)
        non_akshare = [(src, n) for src, n in sources if not str(src).lower().startswith("akshare")]

    engine.dispose()

    cat_counter = Counter(c["category"] for c in classified)
    lines = [
        "# 日线归档健康核查报告",
        "",
        f"- 生成时间（UTC）：{now}",
        f"- 核查窗口：近 {len(trade_days)} 个交易日（stock_daily DISTINCT trade_date）",
        f"- CSI300 预期规模（参考）：~{expected} 行/日",
        "",
        "## 1. 稀疏交易日（行数 < 85% 预期）",
        "",
    ]
    if not classified:
        lines.append("无稀疏日。")
    else:
        lines.append("| 日期 | 行数 | 预期 | 根因分类 | 证据 |")
        lines.append("| --- | ---: | ---: | --- | --- |")
        for c in classified:
            lines.append(
                f"| {c['date']} | {c['rows']} | {c['expected']} | {c['category']} | {c['evidence']} |"
            )
        lines.extend(
            [
                "",
                "### 根因汇总",
                "",
                json.dumps(dict(cat_counter), ensure_ascii=False, indent=2),
            ]
        )

    lines.extend(["", "## 2. source 分布（近窗口）", ""])
    for src, n in sources[:20]:
        flag = " ⚠️" if not str(src).lower().startswith("akshare") else ""
        lines.append(f"- `{src}`: {n}{flag}")
    if non_akshare:
        lines.append("")
        lines.append(f"**告警**：{len(non_akshare)} 个非 akshare 前缀 source。")

    lines.extend(["", "## 3. 连续性 gap > 3 交易日 Top 50", ""])
    if not gaps:
        lines.append("无超阈值 gap。")
    else:
        lines.append("| symbol | gap_start | gap_end | missing_sessions |")
        lines.append("| --- | --- | --- | ---: |")
        for g in gaps:
            lines.append(
                f"| {g['symbol']} | {g['gap_start']} | {g['gap_end']} | {g['missing_sessions']} |"
            )

    lines.extend(
        [
            "",
            f"## 4. 探针：{probe_symbol}（茅台）2025-07",
            "",
            f"- 行数：**{maotai_july['row_count']}**",
            f"- 日期：{', '.join(maotai_july['dates']) or '（无）'}",
            "",
            "### 明细",
            "",
            "```json",
            json.dumps(maotai_july, ensure_ascii=False, indent=2),
            "```",
            "",
            "## 5. 待决策修复方案（仅诊断，未自动修复）",
            "",
            "- **job_not_run**：检查 scheduler / ALPHAFLOW_SCHEDULER_ENABLED / 15:35 close_snapshot cron",
            "- **job_failed**：查 job_run_logs message + close_snapshot 堆栈，修复后手动补归档",
            "- **job_skipped**：确认错峰/yield 策略是否误跳过交易日归档",
            "- **source_no_data / partial_archive**：查 akshare 当日全量接口与 archive 写入路径",
            "- **symbol gap**：对 Top gap 标的跑 stock_daily backfill（单票或批量）",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose stock_daily archive health")
    parser.add_argument("--days", type=int, default=60, help="Trading days to inspect")
    parser.add_argument(
        "--out",
        type=str,
        default=str(ROOT / "docs" / "reports" / "daily_archive_health.md"),
        help="Markdown report path",
    )
    parser.add_argument("--probe-symbol", type=str, default="600519")
    args = parser.parse_args()

    report = build_report(trading_days=args.days, probe_symbol=args.probe_symbol)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    print(f"Wrote {out_path} ({len(report)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
