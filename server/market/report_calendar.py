"""A-share financial report disclosure calendar helpers."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any


def _as_date(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip().replace("/", "-")
    if not s or s.lower() in {"nan", "none", "nat", "-"}:
        return None
    # 20260331
    if len(s) >= 8 and s[:8].isdigit():
        try:
            return date(int(s[0:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            pass
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def expected_latest_report_period(today: date | None = None) -> date:
    """
    Latest report period that *should already be disclosed* by `today`
    under CSRC calendar deadlines:

    - 一季报：当年 4/30 前 → period 03-31
    - 半年报：当年 8/31 前 → period 06-30
    - 三季报：当年 10/31 前 → period 09-30
    - 年报：次年 4/30 前 → period 12-31（但一季报更新，故 4/30 后以 Q1 为准）
    """
    today = today or date.today()
    y = today.year
    if today >= date(y, 10, 31):
        return date(y, 9, 30)
    if today >= date(y, 8, 31):
        return date(y, 6, 30)
    if today >= date(y, 4, 30):
        return date(y, 3, 31)
    # Before Apr 30: prior-year annual not yet past deadline; Q3 of prior year is due
    return date(y - 1, 9, 30)


def period_label(period: date | datetime | str | None) -> str:
    d = _as_date(period)
    if d is None:
        return "未知报告期"
    if d.month == 3 and d.day == 31:
        return f"{d.year}Q1"
    if d.month == 6 and d.day == 30:
        return f"{d.year}H1"
    if d.month == 9 and d.day == 30:
        return f"{d.year}Q3"
    if d.month == 12 and d.day == 31:
        return f"{d.year}年报"
    return d.isoformat()


def is_report_period_fresh(
    report_period: date | datetime | str | None,
    *,
    today: date | None = None,
) -> bool:
    """True when report_period >= expected_latest_report_period(today)."""
    got = _as_date(report_period)
    if got is None:
        return False
    return got >= expected_latest_report_period(today)


def report_staleness(
    report_period: date | datetime | str | None,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Structured staleness verdict for ToolResult / guardrails."""
    today = today or date.today()
    expected = expected_latest_report_period(today)
    got = _as_date(report_period)
    stale = got is None or got < expected
    return {
        "report_stale": stale,
        "report_period": got.isoformat() if got else None,
        "expected_period": expected.isoformat(),
        "report_period_label": period_label(got),
        "expected_period_label": period_label(expected),
        "today": today.isoformat(),
    }
