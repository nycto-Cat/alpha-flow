"""Freshness policy: granularity × trading calendar (no minute-age guilt for daily data)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from server.config import Settings, get_settings
from server.core.tools import ToolResult

Granularity = Literal["realtime", "daily", "report", "slow"]

CN_TZ = ZoneInfo("Asia/Shanghai")

# Applied by run_tool when ToolResult.granularity is unset
TOOL_GRANULARITY_DEFAULTS: dict[str, Granularity] = {
    "query_quote": "realtime",
    "batch_query_quote": "realtime",
    "query_index": "realtime",
    "query_kline": "daily",
    "screen_stocks": "daily",
    "calc_ma": "daily",
    "calc_macd": "daily",
    "calc_kdj": "daily",
    "calc_bollinger": "daily",
    "calc_rsi": "daily",
    "calc_cci": "daily",
    "calc_mom": "daily",
    "calc_wmsr": "daily",
    "calc_kst": "daily",
    "calc_simple_ma": "daily",
    "query_financials": "report",
    "query_announcements": "report",
    "query_disclosure_schedule": "report",
    "fetch_announcement_pdf": "report",
    "query_boards": "slow",
    "query_board_members": "slow",
    "query_tags": "slow",
    "query_by_tag": "slow",
    "assign_tag": "slow",
    "remove_tag": "slow",
    "query_macro": "slow",
    "query_news": "daily",
    "list_instruments": "slow",
    "query_dataset_features": "daily",
    "data_coverage": "slow",
    "calc_ic": "daily",
    "calc_icir": "daily",
    "calc_layer_returns": "daily",
    "mine_factors": "slow",
    "evaluate_factor": "daily",
    "list_alt_families": "slow",
    "seed_alt_factors": "slow",
    "list_valid_factors": "slow",
    "rank_stocks_by_factor": "daily",
    "run_factor_backtest": "daily",
}


def resolve_granularity(tr: ToolResult, *, tool_name: str | None = None) -> Granularity:
    g = (tr.granularity or "").strip().lower() if tr.granularity else ""
    if g in {"realtime", "daily", "report", "slow"}:
        return g  # type: ignore[return-value]
    if tool_name and tool_name in TOOL_GRANULARITY_DEFAULTS:
        return TOOL_GRANULARITY_DEFAULTS[tool_name]
    # source heuristics (direct ToolResult construction / tests)
    src = (tr.source or "").lower()
    if "financial" in src or "announcement" in src or "disclosure" in src:
        return "report"
    if "board" in src or "tag" in src or "classification" in src or "macro" in src:
        return "slow"
    if "quote" in src or "index" in src or "spot" in src:
        return "realtime"
    return "daily"


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _to_cn(dt: datetime) -> datetime:
    return _ensure_aware(dt).astimezone(CN_TZ)


def last_trading_close(now: datetime | None = None) -> datetime:
    from server.plugins.akshare_bridge import last_session_close_asof

    return last_session_close_asof(now)


def is_session_active(now: datetime | None = None) -> bool:
    from server.plugins.akshare_bridge import is_cn_a_session

    return is_cn_a_session(now)


def weekday_trading_days_behind(asof: datetime, last_close: datetime) -> int:
    """How many weekdays is asof.date behind last_close.date (0 if same/newer)."""
    a = _to_cn(asof).date()
    b = _to_cn(last_close).date()
    if a >= b:
        return 0
    n = 0
    d = a
    while d < b:
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def format_close_badge(close: datetime | None = None) -> str:
    close = close or last_trading_close()
    # Include calendar date — clock-only is ambiguous after multi-day outages
    return f"最近收盘 {_to_cn(close).strftime('%Y-%m-%d %H:%M')}"


def format_cn_datetime(
    value: datetime | str | None,
    *,
    fmt: str = "%Y-%m-%d %H:%M:%S",
    empty: str = "—",
) -> str:
    """Format any UTC/aware/naive timestamp for China-local display."""
    if value is None or value == "":
        return empty
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return empty
    return _to_cn(dt).strftime(fmt)


def evaluate_tool_freshness(
    tr: ToolResult,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    tool_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return issue dicts: {code, message, severity} for one ToolResult."""
    settings = settings or get_settings()
    now = _ensure_aware(now or datetime.now(timezone.utc))
    gran = resolve_granularity(tr, tool_name=tool_name)
    data = tr.data if isinstance(tr.data, dict) else {}
    src = tr.source or "unknown"
    asof = _ensure_aware(tr.data_asof)
    out: list[dict[str, Any]] = []

    if gran == "report" or data.get("report_stale") is not None or "financial" in src.lower():
        if data.get("report_stale") is True:
            got = data.get("report_period_label") or data.get("report_date") or "未知"
            exp = data.get("expected_period_label") or data.get("expected_period") or "应披露期"
            out.append(
                {
                    "code": "report_stale",
                    "message": f"财报数据滞后：最新可得 {got}，应披露 {exp}（源 `{src}`）",
                    "severity": "veto",
                }
            )
        return out

    if gran == "realtime":
        close = last_trading_close(now)
        if is_session_active(now):
            age_min = (now - asof).total_seconds() / 60.0
            limit = settings.freshness_quote_min
            if age_min > limit:
                out.append(
                    {
                        "code": "freshness",
                        "message": (
                            f"实时行情源 `{src}` 已过期 {age_min:.0f} 分钟"
                            f"（阈值 {limit} 分钟）；应有交易时段内最新价"
                        ),
                        "severity": "veto",
                    }
                )
        else:
            # Non-session: last close is expected
            if asof + timedelta(minutes=1) >= close:
                out.append(
                    {
                        "code": "asof_close",
                        "message": format_close_badge(close),
                        "severity": "info",
                    }
                )
            else:
                expected = _to_cn(close).strftime("%Y-%m-%d %H:%M")
                got = _to_cn(asof).strftime("%Y-%m-%d %H:%M")
                out.append(
                    {
                        "code": "freshness",
                        "message": (
                            f"行情源 `{src}` 过期：实际截至 {got}，"
                            f"应有最近交易日收盘 {expected}"
                        ),
                        "severity": "veto",
                    }
                )
        return out

    if gran == "slow":
        age_days = (now - asof).total_seconds() / 86400.0
        limit = float(settings.freshness_slow_days)
        if age_days > limit:
            out.append(
                {
                    "code": "freshness",
                    "message": (
                        f"慢更新源 `{src}` 已 {age_days:.0f} 天未更新"
                        f"（阈值 {limit:.0f} 天）"
                    ),
                    "severity": "veto",
                }
            )
        return out

    src_l = src.lower()
    if "news" in src_l and isinstance(data, dict) and data.get("source_ok"):
        # 源/本地库读取成功 ⇒ 管道新鲜，不按"最新一条新闻的日期" veto
        fetched_raw = data.get("fetched_at")
        try:
            fetched = _ensure_aware(datetime.fromisoformat(fetched_raw)) if fetched_raw else asof
        except Exception:  # noqa: BLE001
            fetched = asof
        close = last_trading_close(now)
        tol = max(1, int(settings.freshness_daily_days))
        if weekday_trading_days_behind(fetched, close) > tol:
            out.append(
                {
                    "code": "freshness",
                    "message": f"新闻源 `{src}` 多日未成功读取（fetched_at 落后交易日）",
                    "severity": "veto",
                }
            )
        latest_raw = data.get("latest_item_at")
        if latest_raw:
            try:
                latest_item = _ensure_aware(datetime.fromisoformat(latest_raw))
                behind = weekday_trading_days_behind(latest_item, close)
                if behind > tol:
                    out.append(
                        {
                            "code": "news_content_age",
                            "message": (
                                f"该股最新相关新闻为 {_to_cn(latest_item).strftime('%Y-%m-%d')}"
                                f"（{behind} 个交易日前）；属个股消息面事实，非数据源过期"
                            ),
                            "severity": "info",
                        }
                    )
            except Exception:  # noqa: BLE001
                pass
        return out

    # daily (default): tolerate N trading days ⇒ behind ≤ N passes (strict > like slow)
    close = last_trading_close(now)
    behind = weekday_trading_days_behind(asof, close)
    tol = max(1, int(settings.freshness_daily_days))
    if behind > tol:
        expected = _to_cn(close).strftime("%Y-%m-%d")
        got = _to_cn(asof).strftime("%Y-%m-%d")
        out.append(
            {
                "code": "freshness",
                "message": (
                    f"日线级源 `{src}` 过期：实际交易日 {got}，"
                    f"应 ≥ 最近交易日 {expected}（容忍 {tol} 个交易日，落后 {behind}）"
                ),
                "severity": "veto",
            }
        )
    return out


def apply_tool_granularity_default(name: str, result: ToolResult) -> ToolResult:
    if result.granularity:
        return result
    g = TOOL_GRANULARITY_DEFAULTS.get(name)
    if not g:
        return result
    return result.model_copy(update={"granularity": g})
