"""Monitor check implementations — pluggable readiness probes."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

logger = logging.getLogger("alphaflow.scheduler")


@dataclass
class CheckResult:
    ok: bool
    detail: dict[str, Any]
    message: str = ""


async def run_check(check_type: str, params: dict[str, Any]) -> CheckResult:
    if check_type == "minute_bars_ready":
        return await check_minute_bars_ready(params)
    if check_type == "quote_source_alive":
        return await check_quote_source_alive(params)
    if check_type == "backfill_done":
        return CheckResult(ok=False, detail={"reason": "not_implemented"}, message="backfill_done stub")
    return CheckResult(
        ok=False,
        detail={"reason": "unknown_check_type", "check_type": check_type},
        message=f"unknown check_type: {check_type}",
    )


async def check_minute_bars_ready(params: dict[str, Any]) -> CheckResult:
    """Sample universe symbols; TX/EM must return enough intraday bars for trade_date."""
    from server.market.minute_bars import probe_minute_bars_ready

    td_raw = params.get("trade_date")
    if isinstance(td_raw, date):
        td = td_raw
    elif td_raw:
        td = date.fromisoformat(str(td_raw)[:10])
    else:
        from server.market.capital_flow import resolve_trade_date

        td = await resolve_trade_date(None)

    universe = str(params.get("universe") or "all")
    sample_size = int(params.get("sample_size") or 5)
    min_bars = int(params.get("min_bars") or 40)
    detail = await probe_minute_bars_ready(
        trade_date=td,
        universe=universe,
        sample_size=sample_size,
        min_bars=min_bars,
    )
    ok = bool(detail.get("ready"))
    msg = detail.get("message") or ("ready" if ok else "not ready")
    return CheckResult(ok=ok, detail=detail, message=str(msg))


async def check_quote_source_alive(params: dict[str, Any]) -> CheckResult:
    """Verify a quote/minute source is reachable (lightweight probe)."""
    from server.market.minute_bars import SOURCE_TX, fetch_minute_bars_tx

    symbol = str(params.get("symbol") or "600519")
    try:
        bars = fetch_minute_bars_tx(symbol, "5")
        ok = len(bars) > 0
        return CheckResult(
            ok=ok,
            detail={"symbol": symbol, "bars": len(bars), "source": SOURCE_TX},
            message="quote source ok" if ok else "empty bars",
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            ok=False,
            detail={"symbol": symbol, "error": str(exc)},
            message=str(exc),
        )
