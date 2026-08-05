"""qlib_bridge — research dataset plugin (not a realtime quote source).

Provides Qlib D.features / instruments / coverage for factor mining & backtest.
Realtime quotes belong to akshare_bridge.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from server.config import get_settings
from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

logger = logging.getLogger(__name__)

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None
_LAST_COVERAGE_END: date | None = None
_LAST_UPDATE_AT: datetime | None = None
_LAST_UPDATE_MSG: str = ""

_QLIB_LOCK = threading.RLock()
_QLIB_INITED_URI: str | None = None
_QLIB_INIT_ERROR: str | None = None

STALE_TRADING_DAYS = 1  # coverage < expected last session → stale
DOWN_TRADING_DAYS = 3  # behind > 3 sessions → down (Dashboard red)
DEFAULT_FIELDS = ["$close", "$open", "$high", "$low", "$volume", "$factor"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _touch(asof: datetime | None = None, *, coverage_end: date | None = None) -> None:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_COVERAGE_END
    _LAST_SUCCESS = _now()
    if asof is not None:
        if asof.tzinfo is None:
            asof = asof.replace(tzinfo=timezone.utc)
        _LAST_ASOF = asof
    if coverage_end is not None:
        _LAST_COVERAGE_END = coverage_end


def data_dir() -> Path | None:
    settings = get_settings()
    raw = (settings.qlib_data_dir or os.environ.get("QLIB_DATA_DIR") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p if p.exists() else p  # may not exist yet; callers check


def trading_days_between(start: date, end: date) -> int:
    """Count Mon–Fri days in (start, end] — simplified CN A-share calendar (no holidays)."""
    if end <= start:
        return 0
    n = 0
    d = start + timedelta(days=1)
    while d <= end:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def last_weekday_on_or_before(d: date) -> date:
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_qlib_coverage_date(*, as_of: date | None = None, now: datetime | None = None) -> date:
    """Latest A-share session we expect qlib closed bars for.

    Before 16:00 Asia/Shanghai on a weekday, today's bar is not required yet
    (close snapshot is 15:35). Weekends → previous Friday (approx.).

    For T+1 prediction default score_day, prefer ``resolve_prediction_score_day``
    which uses the qlib trading calendar (handles holidays).
    """
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(get_settings().timezone or "Asia/Shanghai")
    except Exception:  # noqa: BLE001
        tz = timezone(timedelta(hours=8))
    clock = now or datetime.now(tz)
    if as_of is not None:
        return last_weekday_on_or_before(as_of)
    d = clock.date()
    if d.weekday() < 5 and (clock.hour, clock.minute) < (16, 0):
        d = d - timedelta(days=1)
    return last_weekday_on_or_before(d)


def shanghai_now(now: datetime | None = None) -> datetime:
    """Current time in Asia/Shanghai (or configured timezone)."""
    if now is not None:
        if now.tzinfo is None:
            try:
                from zoneinfo import ZoneInfo

                tz = ZoneInfo(get_settings().timezone or "Asia/Shanghai")
            except Exception:  # noqa: BLE001
                tz = timezone(timedelta(hours=8))
            return now.replace(tzinfo=tz)
        return now
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(get_settings().timezone or "Asia/Shanghai")
    except Exception:  # noqa: BLE001
        tz = timezone(timedelta(hours=8))
    return datetime.now(tz)


def is_data_update_window(now: datetime | None = None) -> bool:
    """Daily qlib ingest window: 16:00–18:35 Asia/Shanghai."""
    clock = shanghai_now(now)
    hm = (clock.hour, clock.minute)
    return hm >= (16, 0) and hm <= (18, 35)


def load_trading_calendar_days(*, start: date, end: date) -> list[date]:
    """Trading days in [start, end] from qlib day.txt, D.calendar, or weekday fallback."""
    out: list[date] = []
    root = data_dir()
    if root and root.exists():
        for rel in ("calendars/day.txt", "calendars/days.txt"):
            path = root / rel
            if not path.is_file():
                continue
            try:
                for ln in path.read_text(encoding="utf-8").splitlines():
                    d = _parse_date(ln.strip())
                    if d is not None and start <= d <= end:
                        out.append(d)
            except OSError as exc:
                logger.warning("read calendar range failed: %s", exc)
            if out:
                return sorted(out)

    ok, _msg = ensure_qlib_init()
    if ok:
        try:
            from qlib.data import D

            cal = list(
                D.calendar(
                    start_time=start.isoformat(),
                    end_time=end.isoformat(),
                )
            )
            qlib_days: list[date] = []
            for pd_ts in cal:
                if hasattr(pd_ts, "date"):
                    qlib_days.append(pd_ts.date())
                else:
                    parsed = _parse_date(pd_ts)
                    if parsed is not None:
                        qlib_days.append(parsed)
            if qlib_days:
                return sorted(qlib_days)
        except Exception as exc:  # noqa: BLE001
            logger.info("D.calendar range soft-fail: %s", exc)

    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def resolve_prediction_score_day(*, now: datetime | None = None) -> date:
    """Calendar-aware score day for T+1 prediction (default when date_s omitted).

    Before 16:00 local → last trading day strictly before today.
    At/after 16:00 → last trading day on or before today.
    """
    clock = shanghai_now(now)
    today = clock.date()
    after_close = (clock.hour, clock.minute) >= (16, 0)
    lookback = today - timedelta(days=120)
    days = load_trading_calendar_days(start=lookback, end=today + timedelta(days=5))
    if not days:
        return expected_qlib_coverage_date(now=clock)
    if after_close:
        eligible = [d for d in days if d <= today]
    else:
        eligible = [d for d in days if d < today]
    if not eligible:
        return days[-1]
    return eligible[-1]


def prediction_stale_reason(
    *,
    score_day: date,
    cov_last: date,
    now: datetime | None = None,
) -> str:
    """Tiered skip message when qlib coverage lags score_day."""
    if is_data_update_window(now):
        return "今日数据尚未入库（每日 18:35 自动更新），请稍后再生成"
    return (
        f"数据覆盖至 {cov_last.isoformat()}，期望 {score_day.isoformat()}，请检查数据更新任务"
    )


def evaluate_qlib_coverage(
    last: date | None,
    *,
    as_of: date | None = None,
    source_label: str | None = None,
) -> dict[str, Any]:
    """Map calendar last → fresh / stale / down vs expected session."""
    expected = expected_qlib_coverage_date(as_of=as_of)
    src = source_label or "未知"
    if last is None:
        return {
            "status": "down",
            "expected": expected.isoformat(),
            "last": None,
            "trading_days_behind": None,
            "detail": f"无数据集覆盖日（期望 ≥ {expected.isoformat()}）；请配置 QLIB_DATA_DIR 并运行增量更新",
        }
    gap = trading_days_between(last, expected)
    # Also treat last < expected as at least 1 day behind even if weekday math is 0
    if last < expected and gap == 0:
        gap = 1
    if gap <= 0 and last >= expected:
        status = "fresh"
        detail = f"数据覆盖至 {last.isoformat()}（来源：{src}；截至最近交易日 {expected.isoformat()}）"
    elif gap > DOWN_TRADING_DAYS:
        status = "down"
        detail = (
            f"数据覆盖至 {last.isoformat()}（来源：{src}）；"
            f"落后 {gap} 个交易日（期望 {expected.isoformat()}，>{DOWN_TRADING_DAYS}）— 研究链路不可用"
        )
    else:
        status = "stale"
        detail = (
            f"数据覆盖至 {last.isoformat()}（来源：{src}）；"
            f"落后 {gap} 个交易日（期望 {expected.isoformat()}，阈值 {STALE_TRADING_DAYS}）— 请跑 qlib 数据更新"
        )
    return {
        "status": status,
        "expected": expected.isoformat(),
        "last": last.isoformat(),
        "trading_days_behind": gap,
        "detail": detail,
    }


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10]
    try:
        return date.fromisoformat(s.replace("/", "-"))
    except ValueError:
        return None


def ensure_qlib_init(*, force: bool = False) -> tuple[bool, str]:
    """Thread-safe qlib.init — only re-inits when URI changes or force=True."""
    global _QLIB_INITED_URI, _QLIB_INIT_ERROR
    root = data_dir()
    if root is None or not str(get_settings().qlib_data_dir or os.environ.get("QLIB_DATA_DIR") or "").strip():
        return False, "QLIB_DATA_DIR 未配置"
    if not root.exists():
        return False, f"QLIB_DATA_DIR 不存在: {root}"
    uri = str(root.resolve())
    with _QLIB_LOCK:
        if not force and _QLIB_INITED_URI == uri and _QLIB_INIT_ERROR is None:
            return True, "ok"
        try:
            import qlib
            from qlib.constant import REG_CN

            qlib.init(provider_uri=uri, region=REG_CN, kernels=1)
            try:
                from qlib.config import C

                # Windows spawn + joblib process pool is fragile in tool handlers
                C["joblib_backend"] = "threading"
            except Exception:  # noqa: BLE001
                pass
            _QLIB_INITED_URI = uri
            _QLIB_INIT_ERROR = None
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            _QLIB_INIT_ERROR = str(exc)
            _QLIB_INITED_URI = None
            return False, str(exc)


def _init_qlib() -> tuple[bool, str]:
    """Compatibility alias — prefer ensure_qlib_init."""
    return ensure_qlib_init()


def calendar_coverage() -> tuple[date | None, date | None]:
    """Return (first, last) trading dates from Qlib calendars/day.txt."""
    root = data_dir()
    if not root or not root.exists():
        return None, None
    for rel in ("calendars/day.txt", "calendars/days.txt"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                continue
            return _parse_date(lines[0]), _parse_date(lines[-1])
        except OSError:
            continue
    return None, None


def range_covered_by_qlib(start: date, end: date) -> bool:
    first, last = calendar_coverage()
    if first is None or last is None:
        return False
    return first <= start and end <= last


def _read_calendar_last(root: Path) -> date | None:
    """Prefer calendars/day.txt last line as coverage end."""
    for rel in ("calendars/day.txt", "calendars/days.txt", "calendars/day"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                continue
            return _parse_date(lines[-1])
        except OSError as exc:
            logger.warning("read calendar failed: %s", exc)
    # Fallback: newest mtime under features/
    features = root / "features"
    if features.is_dir():
        newest: float | None = None
        for p in features.rglob("*"):
            if p.is_file():
                newest = max(newest or 0.0, p.stat().st_mtime)
        if newest:
            return datetime.fromtimestamp(newest, tz=timezone.utc).date()
    return None


def _synthetic_panel(
    *,
    instruments: list[str],
    fields: list[str],
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Deterministic wide→long panel when Qlib data is unavailable (factor pipeline demo)."""
    days: list[date] = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    if not days:
        days = [last_weekday_on_or_before(end)]

    rows: list[dict[str, Any]] = []
    for inst in instruments:
        seed = sum(ord(c) for c in inst) % 97
        px = 50.0 + seed
        for i, day in enumerate(days):
            px = px * (1.0 + 0.001 * ((i + seed) % 7 - 3))
            close = round(px, 4)
            open_p = round(close * (1 - 0.002), 4)
            high = round(max(open_p, close) * 1.01, 4)
            low = round(min(open_p, close) * 0.99, 4)
            vol = 1e6 + (seed * 1000 + i * 17) % 500000
            # approximate factor from sine + price path
            factor = round(0.02 * ((i + seed) % 11 - 5) + 0.01 * ((close / 50) - 1), 6)
            fwd = round(0.55 * factor + 0.002 * ((i % 5) - 2), 6)
            amount = round(close * vol, 2)
            vwap = round(amount / vol, 6) if vol else close
            row: dict[str, Any] = {
                "date": day.isoformat(),
                "instrument": inst,
                "$close": close,
                "$open": open_p,
                "$high": high,
                "$low": low,
                "$volume": float(vol),
                "$amount": amount,
                "$vwap": vwap,
                "$factor": factor,
                "factor": factor,
                "label": fwd,
                "fwd_ret": fwd,
            }
            # Map requested fields if present
            for f in fields:
                if f not in row and f.startswith("$"):
                    if "amount" in f:
                        row[f] = amount
                    elif "vwap" in f:
                        row[f] = vwap
                    else:
                        row[f] = close if "close" in f or "open" in f or "high" in f or "low" in f else factor
            rows.append(row)
    return rows


def _normalize_instruments(instruments: Any) -> list[str]:
    if instruments is None or instruments == "" or instruments == "all":
        return ["SH600519", "SZ000001", "SH601318", "SZ000858", "SH600036"]
    if isinstance(instruments, str):
        s = instruments.strip()
        if s.lower() in ("csi300", "csi500", "csiall", "all"):
            # Named universe — stub list; real path uses D.list_instruments
            return ["SH600519", "SZ000001", "SH601318", "SZ000858", "SH600036", "SZ002415"]
        parts = [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]
        return parts or ["SH600519"]
    if isinstance(instruments, (list, tuple)):
        return [str(x).strip() for x in instruments if str(x).strip()] or ["SH600519"]
    return ["SH600519"]


def _normalize_fields(fields: Any) -> list[str]:
    if not fields:
        return list(DEFAULT_FIELDS)
    if isinstance(fields, str):
        raw = [f.strip() for f in fields.split(",") if f.strip()] or list(DEFAULT_FIELDS)
    else:
        raw = [str(f).strip() for f in fields if str(f).strip()] or list(DEFAULT_FIELDS)
    out: list[str] = []
    for f in raw:
        # pandas leftovers poison D.features — normalize or drop
        low = f.lower()
        if ".shift(" in low:
            import re

            m = re.fullmatch(r"close\s*/\s*close\.shift\(\s*(\d+)\s*\)\s*-\s*1", f, re.I)
            if m:
                f = f"$close/Ref($close,{m.group(1)})-1"
            else:
                logger.warning("qlib_bridge: drop non-qlib field %r", f)
                continue
        out.append(f)
    return out or list(DEFAULT_FIELDS)


def list_instruments(market: str = "csi300", **_extra: Any) -> ToolResult:
    """List dataset instruments (Qlib D.list_instruments or stub universe)."""
    market = (market or "csi300").strip() or "csi300"
    ok, msg = _init_qlib()
    instruments: list[str] = []
    source = "plugin.qlib_bridge.list_instruments"
    try:
        if ok:
            from qlib.data import D

            inst_cfg = D.instruments(market)
            instruments = list(D.list_instruments(instruments=inst_cfg, as_list=True))
        else:
            instruments = _normalize_instruments(market)
            source = f"{source}.stub"
    except Exception as exc:  # noqa: BLE001
        logger.info("list_instruments fallback: %s", exc)
        instruments = _normalize_instruments(market)
        source = f"{source}.stub"
        msg = str(exc)

    cov = _LAST_COVERAGE_END
    root = data_dir()
    if root and root.exists():
        cov = _read_calendar_last(root) or cov
    asof = datetime.combine(cov or date.today(), datetime.min.time(), tzinfo=timezone.utc)
    _touch(asof, coverage_end=cov)
    return ToolResult(
        data={
            "market": market,
            "instruments": instruments[:5000],
            "count": len(instruments),
            "qlib_ready": ok,
            "note": None if ok else msg,
        },
        summary=f"数据集标的 {len(instruments)} 只（universe={market}{'，stub' if not ok else ''}）",
        source=source,
        data_asof=asof,
    )


def query_dataset_features(
    instruments: Any = "csi300",
    fields: Any = None,
    start: str | None = None,
    end: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """Qlib D.features-style wide/long panel for factor computation."""
    field_list = _normalize_fields(fields)
    today = date.today()
    end_d = _parse_date(end) or last_weekday_on_or_before(today)
    start_d = _parse_date(start) or (end_d - timedelta(days=120))
    if start_d > end_d:
        start_d, end_d = end_d, start_d

    ok, msg = _init_qlib()
    panel: list[dict[str, Any]] = []
    source = "plugin.qlib_bridge.query_dataset_features"
    mode = "qlib"

    try:
        if ok:
            import pandas as pd
            from qlib.data import D

            inst_arg = instruments
            if isinstance(instruments, str) and instruments.lower() in (
                "csi300",
                "csi500",
                "csiall",
                "all",
            ):
                # Prefer concrete list — D.instruments() returns a config dict on some setups
                try:
                    raw_inst = D.list_instruments(
                        D.instruments(instruments if instruments.lower() != "all" else "all"),
                        as_list=True,
                    )
                    inst_arg = list(raw_inst)[:80] if raw_inst else _normalize_instruments(instruments)
                except Exception:  # noqa: BLE001
                    inst_arg = _normalize_instruments(instruments)
            elif isinstance(instruments, str) and "," not in instruments and len(instruments) <= 12:
                if instruments.lower() in ("csi300", "csi500"):
                    try:
                        raw_inst = D.list_instruments(D.instruments(instruments), as_list=True)
                        inst_arg = list(raw_inst)[:80] if raw_inst else _normalize_instruments(instruments)
                    except Exception:  # noqa: BLE001
                        inst_arg = _normalize_instruments(instruments)
                else:
                    inst_arg = _normalize_instruments(instruments)

            df = D.features(
                inst_arg,
                field_list,
                start_time=start_d.isoformat(),
                end_time=end_d.isoformat(),
            )
            if df is not None and not df.empty:
                # MultiIndex (instrument, datetime) typical
                reset = df.reset_index()
                # Normalize column names
                colmap = {}
                for c in reset.columns:
                    cs = str(c).lower()
                    if cs in ("instrument", "instruments", "symbol"):
                        colmap[c] = "instrument"
                    elif cs in ("datetime", "date", "time"):
                        colmap[c] = "date"
                reset = reset.rename(columns=colmap)
                if "date" in reset.columns:
                    reset["date"] = reset["date"].astype(str).str[:10]
                # Attach factor/label aliases when present
                for col in list(reset.columns):
                    if str(col) in field_list or str(col).startswith("$"):
                        pass
                records = reset.to_dict(orient="records")
                base_fields = {
                    "$close",
                    "$open",
                    "$high",
                    "$low",
                    "$volume",
                    "$amount",
                    "$vwap",
                    "$factor",
                }
                expr_fields = [f for f in field_list if f not in base_fields]
                for r in records:
                    # Prefer computed expression columns as factor
                    if "factor" not in r or r.get("factor") is None:
                        for cand in (*expr_fields, "$factor", field_list[0] if field_list else None):
                            if cand and cand in r and r[cand] is not None:
                                try:
                                    r["factor"] = float(r[cand])
                                except (TypeError, ValueError):
                                    r["factor"] = r[cand]
                                break
                    if "label" not in r and "fwd_ret" not in r:
                        pass
                    panel.append({k: (None if (isinstance(v, float) and pd.isna(v)) else v) for k, v in r.items()})
            elif ok:
                mode = "qlib_empty"
                panel = []
                msg = "empty D.features"
                logger.warning(
                    "query_dataset_features: qlib returned no rows for %s %s→%s",
                    inst_arg,
                    start_d,
                    end_d,
                )
            else:
                raise RuntimeError("empty D.features")
        else:
            raise RuntimeError(msg)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if ok:
            mode = "qlib_error"
            panel = []
            logger.warning("query_dataset_features qlib_error: %s", exc)
        else:
            logger.info("query_dataset_features stub path: %s", exc)
            mode = "stub"
            source = f"{source}.stub"
            insts = _normalize_instruments(instruments)
            panel = _synthetic_panel(instruments=insts, fields=field_list, start=start_d, end=end_d)

    coverage_end = end_d
    if panel:
        dates = [_parse_date(r.get("date")) for r in panel]
        dates_f = [d for d in dates if d]
        if dates_f:
            coverage_end = max(dates_f)
    asof = datetime.combine(coverage_end, datetime.min.time(), tzinfo=timezone.utc)
    _touch(asof, coverage_end=coverage_end)

    # Compact wide preview (dates × first field)
    preview = panel[-5:] if len(panel) > 5 else panel
    return ToolResult(
        data={
            "mode": mode,
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "fields": field_list,
            "row_count": len(panel),
            "panel": panel,
            "preview": preview,
            "coverage_end": coverage_end.isoformat(),
            "note": None if mode == "qlib" else msg,
        },
        summary=(
            f"数据集特征 {len(panel)} 行，字段 {field_list}，"
            f"{start_d}→{coverage_end}（{mode}）"
        ),
        source=source,
        data_asof=asof,
    )


def data_coverage(**_extra: Any) -> ToolResult:
    """Report dataset coverage last trading day (calendars / features)."""
    from server.market.qlib_pipeline import read_meta, source_display

    root = data_dir()
    last: date | None = None
    note = ""
    ok, msg = _init_qlib()
    meta = read_meta(root) if root else {}
    if root and root.exists():
        last = _read_calendar_last(root)
    if last is None and ok:
        try:
            tr = query_dataset_features(
                instruments=["SH600519"],
                fields=["$close"],
                start=(date.today() - timedelta(days=30)).isoformat(),
                end=date.today().isoformat(),
            )
            last = _parse_date((tr.data or {}).get("coverage_end"))
        except Exception as exc:  # noqa: BLE001
            note = str(exc)

    # Never fabricate "today" when real calendar is missing — expose gap honestly
    stub = False
    if last is None:
        stub = True
        note = note or msg or "无有效 calendars/day.txt；请运行 scripts/qlib_data_build.py --full"
        # Keep last as None in data; summary explains

    src_tag = meta.get("primary_source") or ""
    src_label = meta.get("source_label") or (source_display(src_tag) if src_tag else None)
    gap = trading_days_between(last, expected_qlib_coverage_date()) if last else None
    asof = (
        datetime.combine(last, datetime.min.time(), tzinfo=timezone.utc) if last else None
    )
    if last:
        _touch(asof, coverage_end=last)
    ev = evaluate_qlib_coverage(last, source_label=src_label)
    status = str(ev["status"])
    coverage_text = (
        f"数据覆盖至 {last.isoformat()}（来源：{src_label or '未知'}）"
        if last and src_label
        else (f"数据覆盖至 {last.isoformat()}" if last else "数据覆盖未知")
    )
    return ToolResult(
        data={
            "last_trade_date": last.isoformat() if last else None,
            "expected_trade_date": ev.get("expected"),
            "trading_days_behind": ev.get("trading_days_behind") if last else gap,
            "stale_threshold": STALE_TRADING_DAYS,
            "down_threshold": DOWN_TRADING_DAYS,
            "status": status,
            "qlib_data_dir": str(root) if root else None,
            "qlib_ready": ok and not stub,
            "last_update_job_at": _LAST_UPDATE_AT.isoformat() if _LAST_UPDATE_AT else None,
            "last_update_job_msg": _LAST_UPDATE_MSG or None,
            "primary_source": src_tag or None,
            "source_label": src_label,
            "coverage_text": coverage_text,
            "note": note or None,
            "stub": stub,
        },
        summary=(
            str(ev.get("detail") or coverage_text)
            if last is not None
            else note or "数据集未就绪"
        ),
        source="plugin.qlib_bridge.data_coverage",
        data_asof=asof,
    )


def update_dataset_incremental() -> dict[str, Any]:
    """Daily incremental refresh — delegates to qlib_pipeline.run_update."""
    global _LAST_UPDATE_AT, _LAST_UPDATE_MSG
    _LAST_UPDATE_AT = _now()
    root = data_dir()
    if root is None or not str(get_settings().qlib_data_dir or "").strip():
        _LAST_UPDATE_MSG = "跳过：QLIB_DATA_DIR 未配置"
        return {"ok": False, "skipped": True, "message": _LAST_UPDATE_MSG}

    try:
        from server.market.qlib_pipeline import run_update

        result = run_update(universe="all", lookback_days=5, workers=8)
        _LAST_UPDATE_MSG = str(result.get("message") or "")
        last = _parse_date(result.get("last_trade_date"))
        if last:
            _touch(
                datetime.combine(last, datetime.min.time(), tzinfo=timezone.utc),
                coverage_end=last,
            )
        # Marker for ops
        try:
            root.mkdir(parents=True, exist_ok=True)
            (root / ".alphaflow_qlib_update").write_text(_LAST_UPDATE_AT.isoformat(), encoding="utf-8")
        except OSError:
            pass
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("qlib incremental update failed")
        _LAST_UPDATE_MSG = f"增量更新失败: {exc}"
        return {"ok": False, "message": _LAST_UPDATE_MSG, "error": str(exc)}


class QlibBridgePlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="qlib_bridge",
        version="0.3.0",
        category="compute",
        description="研究数据集（Qlib）：因子挖掘/回测数据基础；实时行情由 akshare_bridge 负责",
        env_keys=["QLIB_DATA_DIR"],
        status="active",
    )


    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="list_instruments",
                description="列出研究数据集股票池标的（Qlib instruments）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "market": {"type": "string", "default": "csi300", "description": "csi300/csi500/…"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="query_dataset_features",
                description="查询 Qlib D.features 宽表/面板特征，供因子计算（非实时行情）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "instruments": {
                            "type": "string",
                            "description": "universe 名或逗号分隔代码",
                        },
                        "fields": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "如 $close / $volume / 因子表达式",
                        },
                        "start": {"type": "string"},
                        "end": {"type": "string"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="data_coverage",
                description="报告数据集覆盖的最后交易日与落后交易日数。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "list_instruments": list_instruments,
            "query_dataset_features": query_dataset_features,
            "data_coverage": data_coverage,
        }

    def healthcheck(self) -> bool:
        try:
            r = data_coverage()
            return bool(r.summary)
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        """Dataset freshness: stale if behind ≥1 session; down if behind >3."""
        from server.market.qlib_pipeline import read_meta, source_display

        root = data_dir()
        last = _LAST_COVERAGE_END
        if root and root.exists():
            last = _read_calendar_last(root) or last
        meta = read_meta(root) if root else {}
        src_label = meta.get("source_label") or source_display(meta.get("primary_source"))

        if last is None and not (root and str(get_settings().qlib_data_dir or "").strip()):
            return FreshnessReport(
                source="plugin.qlib_bridge",
                category="compute",
                last_success_at=_LAST_SUCCESS,
                last_data_asof=_LAST_ASOF,
                status="down",
                detail="无数据集覆盖日；请配置 QLIB_DATA_DIR 并运行 qlib_data_build.py --full / 18:35 增量 job",
            )

        ev = evaluate_qlib_coverage(last, source_label=src_label)
        asof = (
            datetime.combine(last, datetime.min.time(), tzinfo=timezone.utc) if last else None
        )
        return FreshnessReport(
            source="plugin.qlib_bridge",
            category="compute",
            last_success_at=_LAST_SUCCESS or _LAST_UPDATE_AT,
            last_data_asof=asof,
            status=ev["status"],  # type: ignore[arg-type]
            detail=str(ev["detail"])[:500],
        )
