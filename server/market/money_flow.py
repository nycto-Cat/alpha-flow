"""Money-flow fetchers: Sina primary, Eastmoney/akshare soft-fail backup."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

import httpx

from server.market.symbol_sources import _HTTP_HEADERS, normalize_symbol, to_prefixed

logger = logging.getLogger(__name__)


def fetch_money_flow_sina(symbol: str, *, days: int = 120) -> list[dict[str, Any]]:
    """Sina 个股资金流向：净流入占比 ratioamount / 主力 r0_ratio。"""
    code = normalize_symbol(symbol)
    pref = to_prefixed(code)
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_zjlrqs"
    params = {
        "page": "1",
        "num": str(max(20, min(int(days), 200))),
        "sort": "opendate",
        "asc": "0",
        "daima": pref,
    }
    headers = {**_HTTP_HEADERS, "Referer": "https://finance.sina.com.cn"}
    with httpx.Client(timeout=15.0, headers=headers, follow_redirects=True) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        payload = r.json()
    if not isinstance(payload, list) or not payload:
        raise RuntimeError("empty Sina money flow")
    rows: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        d = str(item.get("opendate") or "")[:10]
        if len(d) < 10:
            continue
        try:
            ratio = float(item.get("ratioamount"))
        except (TypeError, ValueError):
            ratio = None
        try:
            main_ratio = float(item.get("r0_ratio"))
        except (TypeError, ValueError):
            main_ratio = None
        try:
            net = float(item.get("netamount"))
        except (TypeError, ValueError):
            net = None
        rows.append(
            {
                "date": d,
                "symbol": code,
                "net_ratio": main_ratio if main_ratio is not None else ratio,
                "all_net_ratio": ratio,
                "main_net_ratio": main_ratio,
                "net_amount": net,
                "source": "sina.money_flow",
            }
        )
    rows.sort(key=lambda x: x["date"])
    return rows


def fetch_money_flow_em(symbol: str, *, days: int = 120) -> list[dict[str, Any]]:
    """Eastmoney via akshare stock_individual_fund_flow (soft-fail caller)."""
    import akshare as ak

    code = normalize_symbol(symbol)
    market = "sh" if code.startswith(("5", "6", "9")) else "sz"
    df = ak.stock_individual_fund_flow(stock=code, market=market)
    if df is None or getattr(df, "empty", True):
        raise RuntimeError("empty EM money flow")
    # typical cols: 日期, 主力净流入-净占比, ...
    date_col = next((c for c in df.columns if "日期" in str(c) or str(c).lower() == "date"), df.columns[0])
    ratio_col = next(
        (c for c in df.columns if "主力" in str(c) and "占比" in str(c)),
        next((c for c in df.columns if "净占比" in str(c)), None),
    )
    if ratio_col is None:
        raise RuntimeError("EM money flow missing ratio column")
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        d = str(row[date_col])[:10].replace("/", "-")
        if len(d) < 10:
            continue
        try:
            ratio = float(str(row[ratio_col]).replace("%", "").replace(",", ""))
            # EM often stores percent points (e.g. -5.02); normalize to fraction
            if abs(ratio) > 1.5:
                ratio = ratio / 100.0
        except (TypeError, ValueError):
            continue
        rows.append(
            {
                "date": d,
                "symbol": code,
                "net_ratio": ratio,
                "main_net_ratio": ratio,
                "source": "akshare.money_flow.em",
            }
        )
    rows.sort(key=lambda x: x["date"])
    if days and len(rows) > days:
        rows = rows[-days:]
    return rows


def fetch_money_flow(symbol: str, *, days: int = 120) -> tuple[list[dict[str, Any]], str]:
    try:
        rows = fetch_money_flow_sina(symbol, days=days)
        if rows:
            return rows, "sina.money_flow"
    except Exception as exc:  # noqa: BLE001
        logger.info("Sina money flow soft-fail %s: %s", symbol, exc)
    rows = fetch_money_flow_em(symbol, days=days)
    return rows, "akshare.money_flow.em"


def asof_from_rows(rows: list[dict[str, Any]]) -> datetime | None:
    if not rows:
        return None
    d = str(rows[-1].get("date") or "")[:10]
    try:
        return datetime.fromisoformat(d)
    except ValueError:
        return datetime.combine(date.today(), datetime.min.time())
