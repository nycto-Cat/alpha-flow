"""Research / backtest / factor-eval date windows (call params only; no .env).

Default when start & end omitted:
  end  = latest trading day on or before today (Qlib calendar)
  start = trading day on or before (end − lookback_years calendar years)
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_LOOKBACK_YEARS = 2


def _parse_date(val: Any, default: date | None = None) -> date:
    if val is None or val == "":
        return default or date.today()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10].replace("/", "-")
    if re.fullmatch(r"\d{4}", s):
        return date(int(s), 1, 1)
    if re.fullmatch(r"\d{4}-\d{2}", s):
        y, m = int(s[:4]), int(s[5:7])
        return date(y, m, 1)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return default or date.today()


def _shift_years(d: date, years: int) -> date:
    """Subtract calendar years; clamp Feb 29 → Feb 28 when needed."""
    try:
        return date(d.year - years, d.month, d.day)
    except ValueError:
        return date(d.year - years, d.month, 28)


@lru_cache(maxsize=4)
def _load_qlib_calendar_cached(uri_key: str) -> tuple[date, ...]:
    _ = uri_key
    try:
        from server.plugins.qlib_bridge import data_dir

        root = data_dir()
        if not root or not root.exists():
            return ()
        for rel in ("calendars/day.txt", "calendars/days.txt"):
            path = root / rel
            if not path.is_file():
                continue
            out: list[date] = []
            for ln in path.read_text(encoding="utf-8").splitlines():
                s = ln.strip()
                if not s:
                    continue
                try:
                    out.append(date.fromisoformat(s[:10].replace("/", "-")))
                except ValueError:
                    continue
            if out:
                return tuple(out)
    except Exception as exc:  # noqa: BLE001
        logger.debug("qlib calendar load soft-fail: %s", exc)
    return ()


def load_trading_calendar(*, force: bool = False) -> list[date]:
    """Qlib day calendar; empty if unavailable."""
    try:
        from server.plugins.qlib_bridge import data_dir

        root = data_dir()
        key = str(root.resolve()) if root and root.exists() else ""
    except Exception:  # noqa: BLE001
        key = ""
    if force:
        _load_qlib_calendar_cached.cache_clear()
    return list(_load_qlib_calendar_cached(key))


def _on_or_before(cal: list[date], target: date) -> date | None:
    if not cal:
        return None
    lo, hi = 0, len(cal) - 1
    best: date | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if cal[mid] <= target:
            best = cal[mid]
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _weekday_on_or_before(d: date) -> date:
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def latest_trading_day(*, as_of: date | None = None) -> date:
    """Latest trading day on or before as_of (default today)."""
    as_of = as_of or date.today()
    cal = load_trading_calendar()
    hit = _on_or_before(cal, as_of)
    if hit is not None:
        return hit
    return _weekday_on_or_before(as_of)


def default_research_window(*, lookback_years: int = DEFAULT_LOOKBACK_YEARS) -> tuple[date, date]:
    """end=latest trade day; start=trade day ≤ end−lookback_years."""
    years = max(1, int(lookback_years or DEFAULT_LOOKBACK_YEARS))
    end_d = latest_trading_day()
    target = _shift_years(end_d, years)
    cal = load_trading_calendar()
    start_d = _on_or_before(cal, target)
    if start_d is None:
        start_d = _weekday_on_or_before(target)
    if start_d > end_d:
        start_d, end_d = end_d, start_d
    return start_d, end_d


def resolve_research_window(
    start: Any = None,
    end: Any = None,
    *,
    lookback_years: int = DEFAULT_LOOKBACK_YEARS,
) -> tuple[date, date]:
    """Normalize optional start/end into concrete dates.

    - Both omitted → default_research_window(lookback_years)
    - Year-only (YYYY) → full calendar year (or pair of years)
    - Partial → fill missing side from defaults relative to the other
    """
    s_raw = str(start).strip() if start is not None and str(start).strip() else ""
    e_raw = str(end).strip() if end is not None and str(end).strip() else ""

    if not s_raw and not e_raw:
        return default_research_window(lookback_years=lookback_years)

    if re.fullmatch(r"\d{4}", s_raw) and re.fullmatch(r"\d{4}", e_raw):
        return date(int(s_raw), 1, 1), date(int(e_raw), 12, 31)
    if re.fullmatch(r"\d{4}", s_raw) and not e_raw:
        y = int(s_raw)
        return date(y, 1, 1), date(y, 12, 31)
    if re.fullmatch(r"\d{4}", e_raw) and not s_raw:
        y = int(e_raw)
        return date(y, 1, 1), date(y, 12, 31)

    def_start, def_end = default_research_window(lookback_years=lookback_years)

    if s_raw and e_raw:
        start_d = _parse_date(s_raw, def_start)
        end_d = _parse_date(e_raw, def_end)
        if re.fullmatch(r"\d{4}", e_raw):
            end_d = date(int(e_raw), 12, 31)
        if re.fullmatch(r"\d{4}", s_raw):
            start_d = date(int(s_raw), 1, 1)
    elif s_raw:
        start_d = _parse_date(s_raw, def_start)
        if re.fullmatch(r"\d{4}", s_raw):
            start_d = date(int(s_raw), 1, 1)
            end_d = date(int(s_raw), 12, 31)
        else:
            end_d = def_end
    else:
        end_d = _parse_date(e_raw, def_end)
        if re.fullmatch(r"\d{4}", e_raw):
            end_d = date(int(e_raw), 12, 31)
            start_d = date(int(e_raw), 1, 1)
        else:
            target = _shift_years(end_d, max(1, int(lookback_years or DEFAULT_LOOKBACK_YEARS)))
            cal = load_trading_calendar()
            start_d = _on_or_before(cal, target) or _weekday_on_or_before(target)

    if start_d > end_d:
        start_d, end_d = end_d, start_d
    return start_d, end_d


def window_to_iso(start: date, end: date) -> tuple[str, str]:
    return start.isoformat(), end.isoformat()


def resolve_research_window_iso(
    start: Any = None,
    end: Any = None,
    *,
    lookback_years: int = DEFAULT_LOOKBACK_YEARS,
) -> tuple[str, str]:
    s, e = resolve_research_window(start, end, lookback_years=lookback_years)
    return window_to_iso(s, e)
