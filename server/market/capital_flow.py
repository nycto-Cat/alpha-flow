"""Capital-flow pool: real-source ingest, estimate fallback, aggregate, query."""

from __future__ import annotations

import logging
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.market.failover import SourceSpec, failover_status, run_chain
from server.market.symbol_sources import normalize_symbol
from server.research.freshness import append_status_history
from server.storage.db import get_session_factory
from server.storage.models import (
    Board,
    BoardMember,
    CapitalFlow,
    DataSourceStatus,
    StockDaily,
    StockSnapshot,
    StockTag,
    Tag,
)

logger = logging.getLogger(__name__)

SOURCE_THS = "capital_flow.ths"
SOURCE_EM = "capital_flow.em"
SOURCE_EST = "capital_flow.estimate"
SOURCE_BACKFILL = "backfill.stock_daily"
FAILOVER_KEY = "capital_flow.rank"

METHOD_THS = "real_ths"
METHOD_EM = "real_em"
METHOD_EST = "estimate"

SCOPE_STOCK = "stock"
SCOPE_INDUSTRY = "industry"
SCOPE_BOARD = "board"
SCOPE_MARKET = "market"
SCOPE_EXTERNAL = "external"

MARKET_KEY = "ALL"
EXTERNAL_KEY = "ALL"

_THS_TIMEOUT_S = 90.0
_EM_TIMEOUT_S = 90.0
_FAIL_THRESHOLD = 3
_COOLDOWN_S = 30 * 60

CONSERVATION_TOLERANCE = 0.01  # 1%
MAX_RANGE_DAYS = 750
MAX_CUMULATIVE_KEYS = 8
_REAL_METHODS = frozenset({METHOD_THS, METHOD_EM})
_UNSET = object()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sign(change_pct: float | None) -> float:
    if change_pct is None:
        return 0.0
    if change_pct > 0:
        return 1.0
    if change_pct < 0:
        return -1.0
    return 0.0


def estimate_net_inflow(change_pct: float | None, turnover: float | None) -> float:
    """量价估算净流入：sign(change_pct) × turnover；涨跌幅为 0 记 0。"""
    amt = float(turnover or 0.0)
    return _sign(change_pct) * amt


def infer_external_label(*, net_inflow: float, amount: float, amount_ma5: float | None) -> str:
    """场外推断：入场 | 离场 | 观望。"""
    ma = float(amount_ma5) if amount_ma5 is not None else None
    if ma is None or ma <= 0:
        return "观望"
    if net_inflow > 0 and amount >= ma:
        return "入场"
    if net_inflow < 0 and amount < ma:
        return "离场"
    return "观望"


_CN_AMT_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([万亿]?)\s*$")


def _parse_amount_field(value: Any) -> tuple[float | None, str | None]:
    """Parse THS/EM amount cell → (number, unit) where unit is 万|亿|None.

    Bare numbers keep unit=None (caller applies 万元→元 heuristic).
    Strings like ``-1140.26万`` / ``10.47亿`` return the numeric part + unit.
    """
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, None
    if isinstance(value, (int, float)):
        v = float(value)
        return (v, None) if math.isfinite(v) else (None, None)
    s = str(value).strip().replace(",", "").replace("%", "")
    if not s or s.lower() in {"nan", "none", "-"}:
        return None, None
    m = _CN_AMT_RE.match(s)
    if not m:
        try:
            v = float(s)
            return (v, None) if math.isfinite(v) else (None, None)
        except ValueError:
            return None, None
    v = float(m.group(1))
    unit = m.group(2) or None
    return v, unit


def _to_yuan(value: Any, *, default_wan: bool = True) -> float | None:
    """Convert amount cell to 元. Explicit 万/亿 win; bare THS/EM nums are usually 万元."""
    num, unit = _parse_amount_field(value)
    if num is None:
        return None
    if unit == "亿":
        return num * 1e8
    if unit == "万":
        return num * 1e4
    if not default_wan:
        return num
    # Bare numeric: already-yuan if absurdly large, else 万元
    if abs(num) > 1e10:
        return num
    return num * 1e4


def _pick_float(row: dict[str, Any], *keys: str) -> float | None:
    """Pick first parseable amount among keys, converted to 元."""
    for k in keys:
        if k in row and row[k] is not None:
            v = _to_yuan(row[k])
            if v is not None:
                return v
    return None


def _pick_str(row: dict[str, Any], *keys: str) -> str:
    for k in keys:
        if k in row and row[k] is not None:
            s = str(row[k]).strip()
            if s:
                return s
    return ""


def _normalize_real_rows(df: Any, *, method: str, source: str) -> list[dict[str, Any]]:
    """Parse akshare fund-flow rank DataFrame into stock upsert payloads.

    Field mapping (流入为正):
    - 净额 / 净流入 → net_inflow
    - 大单净额 / 主力净流入* → main_net_inflow（THS 即时榜无大单列时回退为净额）
    """
    if df is None or getattr(df, "empty", True):
        return []
    records = df.to_dict(orient="records")
    out: list[dict[str, Any]] = []
    for raw in records:
        row = {str(k): v for k, v in raw.items()}
        code = _pick_str(row, "代码", "股票代码", "证券代码", "symbol", "code")
        code = normalize_symbol(code) if code else ""
        if not code or len(code) < 5:
            continue
        # 净额 → net_inflow（同花顺即时个股资金榜主键）
        net = _pick_float(row, "净额", "净流入", "今日净流入", "今日主力净流入-净额")
        # 大单净额 → main_net_inflow；THS 无此列时与净额同值（该榜净额即主力口径）
        main = _pick_float(
            row,
            "大单净额",
            "主力净流入-净额",
            "主力净流入",
            "今日主力净流入-净额",
            "今日主力净流入净额",
        )
        if net is None and main is not None:
            net = main
        if main is None and net is not None:
            main = net
        if net is None:
            continue
        gross_in = _pick_float(row, "流入资金", "主力流入", "今日主力流入-净额", "流入")
        gross_out = _pick_float(row, "流出资金", "主力流出", "今日主力流出-净额", "流出")
        amount = _pick_float(row, "成交额", "今日成交额", "amount")
        out.append(
            {
                "scope": SCOPE_STOCK,
                "scope_key": code,
                "net_inflow": float(net),
                "main_net_inflow": float(main) if main is not None else float(net),
                "gross_inflow": float(gross_in) if gross_in is not None else None,
                "gross_outflow": float(gross_out) if gross_out is not None else None,
                "amount": float(amount) if amount is not None else None,
                "method": method,
                "source": source,
                "meta": {"name": _pick_str(row, "名称", "股票简称", "name")},
            }
        )
    return out


def fetch_ths_individual_rank() -> list[dict[str, Any]]:
    import akshare as ak

    df = ak.stock_fund_flow_individual(symbol="即时")
    return _normalize_real_rows(df, method=METHOD_THS, source=SOURCE_THS)


def fetch_em_individual_rank() -> list[dict[str, Any]]:
    import akshare as ak

    df = ak.stock_individual_fund_flow_rank(indicator="今日")
    return _normalize_real_rows(df, method=METHOD_EM, source=SOURCE_EM)


def collect_real_source() -> dict[str, Any]:
    """Try THS then EM via failover chain. Returns {ok, rows, method, source, error}."""
    try:
        rows, tag = run_chain(
            FAILOVER_KEY,
            [
                SourceSpec("ths", SOURCE_THS, _THS_TIMEOUT_S, fetch_ths_individual_rank),
                SourceSpec("em", SOURCE_EM, _EM_TIMEOUT_S, fetch_em_individual_rank),
            ],
            fail_threshold=_FAIL_THRESHOLD,
            cooldown_s=_COOLDOWN_S,
            per_source_cooldown=True,
        )
        method = METHOD_THS if tag == SOURCE_THS else METHOD_EM
        if not rows:
            return {
                "ok": False,
                "rows": [],
                "method": None,
                "source": tag,
                "error": "empty real-source rows",
                "failover": failover_status(FAILOVER_KEY),
            }
        return {
            "ok": True,
            "rows": rows,
            "method": method,
            "source": tag,
            "error": None,
            "failover": failover_status(FAILOVER_KEY),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("capital_flow real source failed: %s", exc)
        return {
            "ok": False,
            "rows": [],
            "method": None,
            "source": None,
            "error": f"{type(exc).__name__}: {exc}",
            "failover": failover_status(FAILOVER_KEY),
        }


async def _upsert_source_status(
    source: str,
    *,
    status: str,
    note: str,
    category: str = "quote",
    success: bool = False,
) -> None:
    now = _now()
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(DataSourceStatus, source)
        if row is None:
            row = DataSourceStatus(
                source=source,
                category=category,
                last_success_at=now if success else None,
                last_data_asof=now if success else None,
                threshold_min=24 * 60,
                status=status,
                detail=append_status_history(
                    {"note": note},
                    now=now,
                    status=status,
                    last_success_at=now if success else None,
                    last_data_asof=now if success else None,
                    note=note,
                ),
            )
            db.add(row)
        else:
            row.category = category
            row.status = status
            if success:
                row.last_success_at = now
                row.last_data_asof = now
            row.detail = append_status_history(
                row.detail,
                now=now,
                status=status,
                last_success_at=row.last_success_at,
                last_data_asof=row.last_data_asof,
                note=note,
            )
            row.updated_at = now
        await db.commit()


async def resolve_trade_date(trade_date: date | None = None) -> date:
    if trade_date is not None:
        return trade_date
    factory = get_session_factory()
    async with factory() as db:
        d = (await db.execute(select(func.max(StockDaily.trade_date)))).scalar_one_or_none()
        if d is not None:
            return d
        # Fall back to snapshot calendar day (CN)
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Shanghai")).date()


async def _load_daily_universe(trade_date: date) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    StockDaily.symbol,
                    StockDaily.change_pct,
                    StockDaily.turnover,
                    StockDaily.industry,
                    StockDaily.name,
                    StockDaily.close,
                ).where(StockDaily.trade_date == trade_date)
            )
        ).all()
    if rows:
        return [
            {
                "symbol": r.symbol,
                "change_pct": r.change_pct,
                "turnover": r.turnover,
                "industry": r.industry or "",
                "name": r.name or "",
                "close": r.close,
            }
            for r in rows
        ]
    # Soft fallback: live snapshots when stock_daily not yet archived
    async with factory() as db:
        snaps = (
            await db.execute(
                select(
                    StockSnapshot.symbol,
                    StockSnapshot.change_pct,
                    StockSnapshot.turnover,
                    StockSnapshot.industry,
                    StockSnapshot.name,
                    StockSnapshot.latest,
                )
            )
        ).all()
    return [
        {
            "symbol": r.symbol,
            "change_pct": r.change_pct,
            "turnover": r.turnover,
            "industry": r.industry or "",
            "name": r.name or "",
            "close": r.latest,
        }
        for r in snaps
    ]


async def _load_prev_closes(trade_date: date, symbols: list[str]) -> dict[str, float]:
    """Previous trading-day close for limit-price calc."""
    if not symbols:
        return {}
    factory = get_session_factory()
    async with factory() as db:
        prev_d = (
            await db.execute(
                select(func.max(StockDaily.trade_date)).where(StockDaily.trade_date < trade_date)
            )
        ).scalar_one_or_none()
        if prev_d is None:
            return {}
        rows = (
            await db.execute(
                select(StockDaily.symbol, StockDaily.close).where(
                    StockDaily.trade_date == prev_d,
                    StockDaily.symbol.in_(symbols),
                    StockDaily.close.is_not(None),
                )
            )
        ).all()
    out: dict[str, float] = {}
    for sym, close in rows:
        code = normalize_symbol(str(sym))
        if code and close is not None:
            out[code] = float(close)
    return out


def _load_ohlc_from_qlib(trade_date: date, symbols: list[str]) -> dict[str, dict[str, float]]:
    """Batch $high/$low/$close/$open for trade_date from local qlib (best-effort)."""
    if not symbols:
        return {}
    try:
        from server.market.qlib_pipeline import qlib_data_root, to_qlib_symbol
        import qlib
        from qlib.constant import REG_CN
        from qlib.data import D
    except Exception:  # noqa: BLE001
        return {}
    root = qlib_data_root()
    if not root.exists():
        return {}
    try:
        qlib.init(provider_uri=str(root.resolve()), region=REG_CN)
        codes = []
        code_to_sym: dict[str, str] = {}
        for s in symbols:
            code = to_qlib_symbol(s).upper()
            codes.append(code)
            code_to_sym[code] = normalize_symbol(s)
        # Deduplicate while preserving order
        uniq = list(dict.fromkeys(codes))
        df = D.features(
            uniq,
            ["$open", "$high", "$low", "$close"],
            start_time=trade_date.isoformat(),
            end_time=trade_date.isoformat(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("qlib ohlc load failed for %s: %s", trade_date, exc)
        return {}
    if df is None or getattr(df, "empty", True):
        return {}
    out: dict[str, dict[str, float]] = {}
    try:
        import pandas as pd

        if isinstance(df.index, pd.MultiIndex):
            # index: instrument, datetime
            for idx, row in df.iterrows():
                inst = str(idx[0]).upper() if isinstance(idx, tuple) else str(idx).upper()
                sym = code_to_sym.get(inst) or normalize_symbol(inst)
                try:
                    out[sym] = {
                        "open": float(row["$open"]),
                        "high": float(row["$high"]),
                        "low": float(row["$low"]),
                        "close": float(row["$close"]),
                    }
                except (TypeError, ValueError, KeyError):
                    continue
        else:
            # Single instrument fallback
            if len(uniq) == 1:
                row = df.iloc[-1]
                sym = code_to_sym.get(uniq[0]) or normalize_symbol(uniq[0])
                out[sym] = {
                    "open": float(row["$open"]),
                    "high": float(row["$high"]),
                    "low": float(row["$low"]),
                    "close": float(row["$close"]),
                }
    except Exception as exc:  # noqa: BLE001
        logger.warning("qlib ohlc parse failed: %s", exc)
        return {}
    return out


def annotate_limit_state_meta(
    stock_rows: list[dict[str, Any]],
    *,
    ohlc_by_symbol: dict[str, dict[str, float]],
    prev_close_by_symbol: dict[str, float],
) -> list[dict[str, Any]]:
    """Write meta.limit_state / real_reliability onto stock capital-flow rows."""
    from server.market.quote_fields import (
        LIMIT_RELIABILITY_NOTE,
        detect_limit_state,
        limit_pct,
    )

    for r in stock_rows:
        sym = normalize_symbol(str(r.get("scope_key") or ""))
        if not sym:
            continue
        meta = dict(r.get("meta") or {})
        name = str(meta.get("name") or "")
        bar = ohlc_by_symbol.get(sym) or {}
        state = detect_limit_state(
            symbol=sym,
            name=name,
            high=bar.get("high"),
            low=bar.get("low"),
            close=bar.get("close"),
            prev_close=prev_close_by_symbol.get(sym),
        )
        if state:
            meta["limit_state"] = state
            is_real = str(r.get("method") or "") in _REAL_METHODS
            net = float(r.get("net_inflow") or 0)
            main = r.get("main_net_inflow")
            main_v = float(main) if main is not None else net
            if is_real and (net < 0 or main_v < 0):
                meta["real_reliability"] = "low"
                meta["real_reliability_note"] = LIMIT_RELIABILITY_NOTE
            meta["limit_pct"] = limit_pct(sym, name)
        r["meta"] = meta
    return stock_rows


async def attach_limit_state_to_stocks(
    stock_rows: list[dict[str, Any]],
    trade_date: date,
) -> list[dict[str, Any]]:
    """Job helper: load OHLC + prev_close and annotate limit_state on stock rows."""
    from server.market.quote_fields import limit_pct

    symbols = [
        normalize_symbol(str(r.get("scope_key") or ""))
        for r in stock_rows
        if r.get("scope_key")
    ]
    symbols = [s for s in symbols if s]
    prev_map = await _load_prev_closes(trade_date, symbols)

    # Prefer near-limit / real-source rows for qlib OHLC batch
    slim: list[str] = []
    for r in stock_rows:
        sym = normalize_symbol(str(r.get("scope_key") or ""))
        if not sym:
            continue
        name = str((r.get("meta") or {}).get("name") or "")
        chg = (r.get("meta") or {}).get("change_pct")
        lim = limit_pct(sym, name) * 100.0
        near_limit = chg is not None and float(chg) >= lim * 0.9
        is_real = str(r.get("method") or "") in _REAL_METHODS
        if near_limit or (is_real and float(r.get("net_inflow") or 0) < 0):
            slim.append(sym)
    slim = list(dict.fromkeys(slim)) or symbols[:800]

    ohlc: dict[str, dict[str, float]] = {}
    for i in range(0, len(slim), 600):
        ohlc.update(_load_ohlc_from_qlib(trade_date, slim[i : i + 600]))

    return annotate_limit_state_meta(
        stock_rows,
        ohlc_by_symbol=ohlc,
        prev_close_by_symbol=prev_map,
    )


async def upsert_capital_rows(
    trade_date: date,
    payloads: list[dict[str, Any]],
    *,
    chunk: int = 500,
) -> int:
    if not payloads:
        return 0
    values: list[dict[str, Any]] = []
    for p in payloads:
        values.append(
            {
                "scope": p["scope"],
                "scope_key": str(p["scope_key"])[:128],
                "trade_date": trade_date,
                "net_inflow": float(p["net_inflow"]),
                "main_net_inflow": p.get("main_net_inflow"),
                "est_net_inflow": p.get("est_net_inflow"),
                "gross_inflow": p.get("gross_inflow"),
                "gross_outflow": p.get("gross_outflow"),
                "amount": p.get("amount"),
                "method": p["method"],
                "source": p.get("source") or "",
                "meta": dict(p.get("meta") or {}),
            }
        )
    factory = get_session_factory()
    written = 0
    async with factory() as db:
        for i in range(0, len(values), chunk):
            part = values[i : i + chunk]
            stmt = pg_insert(CapitalFlow).values(part)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_capital_flows_scope_key_date",
                set_={
                    "net_inflow": stmt.excluded.net_inflow,
                    "main_net_inflow": stmt.excluded.main_net_inflow,
                    "est_net_inflow": stmt.excluded.est_net_inflow,
                    "gross_inflow": stmt.excluded.gross_inflow,
                    "gross_outflow": stmt.excluded.gross_outflow,
                    "amount": stmt.excluded.amount,
                    "method": stmt.excluded.method,
                    "source": stmt.excluded.source,
                    "meta": stmt.excluded.meta,
                },
            )
            await db.execute(stmt)
            written += len(part)
        await db.commit()
    return written


def merge_stock_rows(
    universe: list[dict[str, Any]],
    real_by_symbol: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Always compute est; prefer real net when available."""
    out: list[dict[str, Any]] = []
    for u in universe:
        sym = normalize_symbol(u["symbol"])
        est = estimate_net_inflow(u.get("change_pct"), u.get("turnover"))
        real = real_by_symbol.get(sym)
        amount = float(u["turnover"]) if u.get("turnover") is not None else None
        if real is not None:
            out.append(
                {
                    "scope": SCOPE_STOCK,
                    "scope_key": sym,
                    "net_inflow": float(real["net_inflow"]),
                    "main_net_inflow": real.get("main_net_inflow"),
                    "est_net_inflow": est,
                    "gross_inflow": real.get("gross_inflow"),
                    "gross_outflow": real.get("gross_outflow"),
                    "amount": real.get("amount") if real.get("amount") is not None else amount,
                    "method": real["method"],
                    "source": real.get("source") or "",
                    "meta": {
                        **dict(real.get("meta") or {}),
                        "name": (real.get("meta") or {}).get("name") or u.get("name") or "",
                        "industry": u.get("industry") or "",
                        "change_pct": u.get("change_pct"),
                    },
                }
            )
        else:
            out.append(
                {
                    "scope": SCOPE_STOCK,
                    "scope_key": sym,
                    "net_inflow": est,
                    "main_net_inflow": None,  # 估算禁止写作主力净流入
                    "est_net_inflow": est,
                    "gross_inflow": None,
                    "gross_outflow": None,
                    "amount": amount,
                    "method": METHOD_EST,
                    "source": SOURCE_EST,
                    "meta": {
                        "name": u.get("name") or "",
                        "industry": u.get("industry") or "",
                        "estimate": True,
                        "change_pct": u.get("change_pct"),
                    },
                }
            )
    return out


def aggregate_by_industry(stock_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, float | str | None]] = {}
    for r in stock_rows:
        ind = str((r.get("meta") or {}).get("industry") or "").strip() or "未知"
        b = buckets.setdefault(
            ind,
            {"net": 0.0, "est": 0.0, "amount": 0.0, "methods": set()},  # type: ignore[dict-item]
        )
        b["net"] = float(b["net"] or 0) + float(r["net_inflow"])
        b["est"] = float(b["est"] or 0) + float(r.get("est_net_inflow") or 0)
        b["amount"] = float(b["amount"] or 0) + float(r.get("amount") or 0)
        methods: set[str] = b["methods"]  # type: ignore[assignment]
        methods.add(str(r["method"]))
    out: list[dict[str, Any]] = []
    for ind, b in buckets.items():
        methods = b["methods"]  # type: ignore[assignment]
        method = METHOD_EST if methods == {METHOD_EST} else (
            next(iter(methods)) if len(methods) == 1 else "mixed"
        )
        # Persist method as estimate/real_*; mixed → keep dominant real if any
        persist_method = METHOD_EST
        if METHOD_THS in methods:
            persist_method = METHOD_THS
        elif METHOD_EM in methods:
            persist_method = METHOD_EM
        out.append(
            {
                "scope": SCOPE_INDUSTRY,
                "scope_key": ind[:128],
                "net_inflow": float(b["net"] or 0),
                "main_net_inflow": None,
                "est_net_inflow": float(b["est"] or 0),
                "gross_inflow": None,
                "gross_outflow": None,
                "amount": float(b["amount"] or 0),
                "method": persist_method if method != "mixed" else persist_method,
                "source": "capital_flow.aggregate.industry",
                "meta": {"methods": sorted(methods), "mixed": method == "mixed"},
            }
        )
    return out


async def aggregate_boards_and_tags(
    stock_by_symbol: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    out: list[dict[str, Any]] = []
    async with factory() as db:
        board_rows = (
            await db.execute(
                select(Board.id, Board.name, BoardMember.symbol).join(
                    BoardMember, BoardMember.board_id == Board.id
                )
            )
        ).all()
        tag_rows = (
            await db.execute(
                select(Tag.id, Tag.name, StockTag.symbol).join(StockTag, StockTag.tag_id == Tag.id)
            )
        ).all()

    board_map: dict[str, list[str]] = {}
    board_names: dict[str, str] = {}
    for bid, name, sym in board_rows:
        board_names[bid] = name
        board_map.setdefault(bid, []).append(normalize_symbol(sym))

    for bid, symbols in board_map.items():
        name = board_names.get(bid) or bid
        net = est = amount = 0.0
        methods: set[str] = set()
        n = 0
        for sym in symbols:
            r = stock_by_symbol.get(sym)
            if not r:
                continue
            n += 1
            net += float(r["net_inflow"])
            est += float(r.get("est_net_inflow") or 0)
            amount += float(r.get("amount") or 0)
            methods.add(str(r["method"]))
        if n == 0:
            continue
        persist_method = METHOD_EST
        if METHOD_THS in methods:
            persist_method = METHOD_THS
        elif METHOD_EM in methods:
            persist_method = METHOD_EM
        out.append(
            {
                "scope": SCOPE_BOARD,
                "scope_key": name[:128],
                "net_inflow": net,
                "main_net_inflow": None,
                "est_net_inflow": est,
                "gross_inflow": None,
                "gross_outflow": None,
                "amount": amount,
                "method": persist_method,
                "source": "capital_flow.aggregate.board",
                "meta": {"board_id": bid, "member_count": n, "methods": sorted(methods)},
            }
        )

    tag_map: dict[str, list[str]] = {}
    tag_names: dict[str, str] = {}
    for tid, name, sym in tag_rows:
        tag_names[tid] = name
        tag_map.setdefault(tid, []).append(normalize_symbol(sym))

    for tid, symbols in tag_map.items():
        name = tag_names.get(tid) or tid
        net = est = amount = 0.0
        methods: set[str] = set()
        n = 0
        for sym in symbols:
            r = stock_by_symbol.get(sym)
            if not r:
                continue
            n += 1
            net += float(r["net_inflow"])
            est += float(r.get("est_net_inflow") or 0)
            amount += float(r.get("amount") or 0)
            methods.add(str(r["method"]))
        if n == 0:
            continue
        persist_method = METHOD_EST
        if METHOD_THS in methods:
            persist_method = METHOD_THS
        elif METHOD_EM in methods:
            persist_method = METHOD_EM
        out.append(
            {
                "scope": SCOPE_BOARD,
                "scope_key": name[:128],
                "net_inflow": net,
                "main_net_inflow": None,
                "est_net_inflow": est,
                "gross_inflow": None,
                "gross_outflow": None,
                "amount": amount,
                "method": persist_method,
                "source": "capital_flow.aggregate.tag",
                "meta": {"tag_id": tid, "member_count": n, "methods": sorted(methods), "kind": "tag"},
            }
        )
    return out


def aggregate_market(stock_rows: list[dict[str, Any]]) -> dict[str, Any]:
    net = sum(float(r["net_inflow"]) for r in stock_rows)
    est = sum(float(r.get("est_net_inflow") or 0) for r in stock_rows)
    amount = sum(float(r.get("amount") or 0) for r in stock_rows)
    methods = {str(r["method"]) for r in stock_rows}
    real_n = sum(1 for r in stock_rows if r["method"] in (METHOD_THS, METHOD_EM))
    persist_method = METHOD_EST
    if METHOD_THS in methods:
        persist_method = METHOD_THS
    elif METHOD_EM in methods:
        persist_method = METHOD_EM
    return {
        "scope": SCOPE_MARKET,
        "scope_key": MARKET_KEY,
        "net_inflow": net,
        "main_net_inflow": None,
        "est_net_inflow": est,
        "gross_inflow": None,
        "gross_outflow": None,
        "amount": amount,
        "method": persist_method,
        "source": "capital_flow.aggregate.market",
        "meta": {
            "stock_count": len(stock_rows),
            "real_coverage": (real_n / len(stock_rows)) if stock_rows else 0.0,
            "methods": sorted(methods),
        },
    }


def compute_amount_ma5(prior_amounts: list[float | None]) -> float | None:
    """成交额可得均值；窗口前不足 5 日用已有样本，完全无历史则 null。"""
    amounts = [float(a) for a in prior_amounts if a is not None]
    if not amounts:
        return None
    return sum(amounts) / len(amounts)


async def _amount_ma5(trade_date: date, today_amount: float) -> float | None:
    del today_amount  # 不足历史时记 null，禁止用当日成交额冒充 MA5
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CapitalFlow.amount, CapitalFlow.trade_date)
                .where(
                    CapitalFlow.scope == SCOPE_MARKET,
                    CapitalFlow.scope_key == MARKET_KEY,
                    CapitalFlow.trade_date < trade_date,
                )
                .order_by(CapitalFlow.trade_date.desc())
                .limit(5)
            )
        ).all()
    return compute_amount_ma5([r.amount for r in rows])


def build_external_payload(
    market_row: dict[str, Any],
    *,
    amount_ma5: float | None,
) -> dict[str, Any]:
    """Construct external scope row from market aggregate + MA5 (shared by job/backfill)."""
    amount = float(market_row.get("amount") or 0)
    net = float(market_row["net_inflow"])
    deviation = None
    if amount_ma5 and amount_ma5 > 0:
        deviation = (amount - amount_ma5) / amount_ma5
    label = infer_external_label(net_inflow=net, amount=amount, amount_ma5=amount_ma5)
    return {
        "scope": SCOPE_EXTERNAL,
        "scope_key": EXTERNAL_KEY,
        "net_inflow": net,  # 场内净流入合计（守恒残差记录）
        "main_net_inflow": None,
        "est_net_inflow": float(market_row.get("est_net_inflow") or 0),
        "gross_inflow": None,
        "gross_outflow": None,
        "amount": amount,
        "method": market_row.get("method") or METHOD_EST,
        "source": "capital_flow.aggregate.external",
        "meta": {
            "label": label,
            "amount_ma5": amount_ma5,
            "amount_deviation": deviation,
            "market_net_inflow": net,
            "note": "external 记录场内水位与成交额偏离度推断",
        },
    }


async def build_external_row(
    trade_date: date,
    market_row: dict[str, Any],
    *,
    amount_ma5: float | None | object = _UNSET,
) -> dict[str, Any]:
    amount = float(market_row.get("amount") or 0)
    if amount_ma5 is _UNSET:
        ma5 = await _amount_ma5(trade_date, amount)
    else:
        ma5 = amount_ma5  # type: ignore[assignment]
    return build_external_payload(market_row, amount_ma5=ma5)


async def aggregate_day_from_stocks(
    stock_rows: list[dict[str, Any]],
    trade_date: date,
    *,
    amount_ma5: float | None | object = _UNSET,
) -> dict[str, Any]:
    """Shared day aggregation used by daily job and historical backfill.

    Returns industry/board/market/external payloads (not yet persisted).
    """
    industry_rows = aggregate_by_industry(stock_rows)
    stock_by = {r["scope_key"]: r for r in stock_rows}
    board_rows = await aggregate_boards_and_tags(stock_by)
    market_row = aggregate_market(stock_rows)
    external_row = await build_external_row(trade_date, market_row, amount_ma5=amount_ma5)
    return {
        "industry_rows": industry_rows,
        "board_rows": board_rows,
        "market_row": market_row,
        "external_row": external_row,
        "agg_payloads": industry_rows + board_rows + [market_row, external_row],
    }


def check_conservation(
    stock_sum: float,
    industry_sum: float,
    market_net: float,
    *,
    tol: float = CONSERVATION_TOLERANCE,
) -> dict[str, Any]:
    """Assert Σstock ≈ Σindustry ≈ market within tolerance."""
    def _ok(a: float, b: float) -> bool:
        base = max(abs(a), abs(b), 1.0)
        return abs(a - b) / base <= tol

    ok_si = _ok(stock_sum, industry_sum)
    ok_sm = _ok(stock_sum, market_net)
    ok_im = _ok(industry_sum, market_net)
    return {
        "ok": ok_si and ok_sm and ok_im,
        "stock_sum": stock_sum,
        "industry_sum": industry_sum,
        "market_net": market_net,
        "ok_stock_industry": ok_si,
        "ok_stock_market": ok_sm,
        "ok_industry_market": ok_im,
        "tolerance": tol,
    }


async def run_capital_flow_job(*, trade_date: date | None = None) -> dict[str, Any]:
    """Full daily pipeline: real → estimate merge → aggregate → conservation."""
    import asyncio

    td = await resolve_trade_date(trade_date)
    real = await asyncio.to_thread(collect_real_source)

    # Record per-source status from failover
    fo = real.get("failover") or {}
    sources_info = (fo.get("sources") or {}) if isinstance(fo, dict) else {}
    for sid, src_name in (("ths", SOURCE_THS), ("em", SOURCE_EM)):
        ss = sources_info.get(sid) or {}
        if real.get("ok") and real.get("source") == src_name:
            await _upsert_source_status(
                src_name, status="fresh", note=f"ok rows={len(real.get('rows') or [])}", success=True
            )
        elif ss.get("fail_count", 0) > 0 or ss.get("last_error"):
            await _upsert_source_status(
                src_name,
                status="down" if int(ss.get("fail_count") or 0) >= _FAIL_THRESHOLD else "stale",
                note=str(ss.get("last_error") or real.get("error") or "fail"),
                success=False,
            )
        elif not real.get("ok"):
            await _upsert_source_status(
                src_name,
                status="down",
                note=str(real.get("error") or "unavailable"),
                success=False,
            )

    real_rows = list(real.get("rows") or [])
    real_by = {r["scope_key"]: r for r in real_rows}
    universe = await _load_daily_universe(td)
    stock_rows = merge_stock_rows(universe, real_by)
    try:
        stock_rows = await attach_limit_state_to_stocks(stock_rows, td)
    except Exception as exc:  # noqa: BLE001
        logger.warning("attach_limit_state_to_stocks failed: %s", exc)
    stock_written = await upsert_capital_rows(td, stock_rows)

    agg = await aggregate_day_from_stocks(stock_rows, td)
    industry_rows = agg["industry_rows"]
    board_rows = agg["board_rows"]
    market_row = agg["market_row"]
    external_row = agg["external_row"]

    # Replace aggregate scopes for the day (avoid stale industry/board keys)
    factory = get_session_factory()
    async with factory() as db:
        await db.execute(
            delete(CapitalFlow).where(
                CapitalFlow.trade_date == td,
                CapitalFlow.scope.in_([SCOPE_INDUSTRY, SCOPE_BOARD, SCOPE_MARKET, SCOPE_EXTERNAL]),
            )
        )
        await db.commit()

    agg_written = await upsert_capital_rows(td, agg["agg_payloads"])

    stock_sum = sum(float(r["net_inflow"]) for r in stock_rows)
    industry_sum = sum(float(r["net_inflow"]) for r in industry_rows)
    cons = check_conservation(stock_sum, industry_sum, float(market_row["net_inflow"]))
    if not cons["ok"]:
        await _upsert_source_status(
            "capital_flow.conservation",
            status="warning",
            note=(
                f"守恒校验失败 stock={cons['stock_sum']:.0f} "
                f"industry={cons['industry_sum']:.0f} market={cons['market_net']:.0f}"
            ),
            category="quote",
            success=False,
        )
    else:
        await _upsert_source_status(
            "capital_flow.conservation",
            status="fresh",
            note="守恒校验通过",
            success=True,
        )

    real_n = sum(1 for r in stock_rows if r["method"] in (METHOD_THS, METHOD_EM))
    coverage = (real_n / len(stock_rows)) if stock_rows else 0.0
    label = (external_row.get("meta") or {}).get("label") or "观望"

    # Top industries for push
    sorted_ind = sorted(industry_rows, key=lambda x: float(x["net_inflow"]), reverse=True)
    top_in = sorted_ind[:3]
    top_out = list(reversed(sorted_ind[-3:])) if len(sorted_ind) >= 3 else list(reversed(sorted_ind))

    return {
        "ok": True,
        "trade_date": td.isoformat(),
        "real_ok": bool(real.get("ok")),
        "real_source": real.get("source"),
        "real_error": real.get("error"),
        "stock_count": len(stock_rows),
        "stock_written": stock_written,
        "agg_written": agg_written,
        "industry_count": len(industry_rows),
        "board_count": len(board_rows),
        "market_net_inflow": float(market_row["net_inflow"]),
        "market_amount": float(market_row.get("amount") or 0),
        "real_coverage": coverage,
        "external_label": label,
        "conservation": cons,
        "top_inflow_industries": [
            {"key": r["scope_key"], "net_inflow": r["net_inflow"]} for r in top_in
        ],
        "top_outflow_industries": [
            {"key": r["scope_key"], "net_inflow": r["net_inflow"]} for r in top_out
        ],
        "has_estimate": coverage < 1.0 or any(r["method"] == METHOD_EST for r in stock_rows),
    }


# ── Query helpers (API / tools) ──────────────────────────────────────────────


def _method_dist(rows: list[CapitalFlow]) -> dict[str, int]:
    dist: dict[str, int] = {}
    for r in rows:
        dist[r.method] = dist.get(r.method, 0) + 1
    return dist


def _estimate_ratio_from_dist(dist: dict[str, int]) -> float:
    total = sum(dist.values())
    if total <= 0:
        return 1.0
    return float(dist.get(METHOD_EST, 0)) / float(total)


def _method_label(methods: set[str] | list[str]) -> str:
    ms = set(methods)
    if ms & _REAL_METHODS:
        return "真实"
    return "估算"


def _row_dict(r: CapitalFlow) -> dict[str, Any]:
    return {
        "scope": r.scope,
        "scope_key": r.scope_key,
        "trade_date": r.trade_date.isoformat(),
        "net_inflow": r.net_inflow,
        "main_net_inflow": r.main_net_inflow,
        "est_net_inflow": r.est_net_inflow,
        "gross_inflow": r.gross_inflow,
        "gross_outflow": r.gross_outflow,
        "amount": r.amount,
        "method": r.method,
        "source": r.source,
        "meta": dict(r.meta or {}),
    }


def parse_iso_date(value: str | date | None, *, field: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    s = str(value).strip()
    # Convenience relatives used in verification / UI helpers
    today = datetime.now(timezone.utc).date()
    rel = {
        "-1Y": 365,
        "-6M": 182,
        "-3M": 90,
        "-1M": 30,
    }
    if s.upper() in rel:
        return today - timedelta(days=rel[s.upper()])
    try:
        return date.fromisoformat(s[:10])
    except ValueError as exc:
        raise ValueError(f"{field} must be YYYY-MM-DD, got {value!r}") from exc


def _validate_range(start: date, end: date) -> None:
    if end < start:
        raise ValueError("end must be >= start")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError(f"date range exceeds {MAX_RANGE_DAYS} days")


_real_since_cache: tuple[float, str | None] | None = None
_REAL_SINCE_TTL_S = 3600.0


async def resolve_real_since() -> str | None:
    """Earliest trade_date with a real fund-flow method (THS/EM). Cached 1h."""
    global _real_since_cache
    now = time.monotonic()
    if _real_since_cache is not None and now - _real_since_cache[0] < _REAL_SINCE_TTL_S:
        return _real_since_cache[1]
    factory = get_session_factory()
    async with factory() as db:
        d = (
            await db.execute(
                select(func.min(CapitalFlow.trade_date)).where(
                    CapitalFlow.method.in_(list(_REAL_METHODS))
                )
            )
        ).scalar_one_or_none()
    val = d.isoformat() if d else None
    _real_since_cache = (now, val)
    return val


def stock_flow_summary(rows: list[CapitalFlow]) -> dict[str, Any]:
    """Summary for stock detail panel: 5/20d net, streak, latest method label."""
    if not rows:
        return {
            "net_5d": None,
            "net_20d": None,
            "streak": 0,
            "streak_direction": None,
            "method_label": "估算",
            "latest_method": METHOD_EST,
        }
    nets = [float(r.net_inflow) for r in rows]
    net_5 = sum(nets[-5:]) if len(nets) >= 1 else None
    net_20 = sum(nets[-20:]) if len(nets) >= 1 else None
    streak = 0
    streak_dir: str | None = None
    if nets:
        last = nets[-1]
        if last > 0:
            streak_dir = "inflow"
            for v in reversed(nets):
                if v > 0:
                    streak += 1
                else:
                    break
        elif last < 0:
            streak_dir = "outflow"
            for v in reversed(nets):
                if v < 0:
                    streak += 1
                else:
                    break
    latest = rows[-1]
    method = str(latest.method or METHOD_EST)
    method_label = "真实" if method in (METHOD_THS, METHOD_EM) else "估算"
    latest_net = float(latest.net_inflow)
    latest_est = (
        float(latest.est_net_inflow) if latest.est_net_inflow is not None else None
    )
    caliber_split = (
        latest_est is not None
        and latest_net != 0
        and latest_est != 0
        and (latest_net * latest_est) < 0
    )
    latest_meta = dict(getattr(latest, "meta", None) or {})
    return {
        "net_5d": net_5,
        "net_20d": net_20,
        "streak": streak,
        "streak_direction": streak_dir,
        "method_label": method_label,
        "latest_method": method,
        "latest_net_inflow": latest_net,
        "latest_main_net_inflow": latest.main_net_inflow,
        "latest_est_net_inflow": latest_est,
        "caliber_split": caliber_split,
        "limit_state": latest_meta.get("limit_state"),
        "real_reliability": latest_meta.get("real_reliability"),
        "real_reliability_note": latest_meta.get("real_reliability_note"),
    }


async def query_flow(
    scope: str,
    key: str,
    *,
    days: int = 20,
) -> dict[str, Any]:
    scope = (scope or "").strip().lower()
    key = (key or "").strip()
    if scope == SCOPE_STOCK:
        key = normalize_symbol(key)
    days = max(1, min(int(days or 20), 250))
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CapitalFlow)
                .where(CapitalFlow.scope == scope, CapitalFlow.scope_key == key)
                .order_by(CapitalFlow.trade_date.desc())
                .limit(days)
            )
        ).scalars().all()
    rows = list(reversed(rows))
    dist = _method_dist(rows)
    has_est = METHOD_EST in dist or any(
        (r.meta or {}).get("estimate") or (r.meta or {}).get("mixed") for r in rows
    )
    asof = rows[-1].trade_date.isoformat() if rows else None
    out: dict[str, Any] = {
        "ok": True,
        "scope": scope,
        "key": key,
        "days": days,
        "items": [_row_dict(r) for r in rows],
        "method_dist": dist,
        "estimate_ratio": _estimate_ratio_from_dist(dist),
        "has_estimate": has_est,
        "data_asof": asof,
        "real_since": await resolve_real_since(),
        "granularity": "daily",
    }
    if scope == SCOPE_STOCK:
        out["summary"] = stock_flow_summary(rows)
    return out



def _cap_filter_to_yuan(v: float | None) -> float | None:
    """Accept 亿元 (<1e6) or 元 (>=1e6) for market-cap filters."""
    if v is None:
        return None
    if abs(v) < 1e6:
        return float(v) * 1e8
    return float(v)


def _rank_filters_applied(
    *,
    price_min: float | None,
    price_max: float | None,
    market_cap_min: float | None,
    market_cap_max: float | None,
    pe_max: float | None,
) -> dict[str, float]:
    out: dict[str, float] = {}
    if price_min is not None:
        out["price_min"] = float(price_min)
    if price_max is not None:
        out["price_max"] = float(price_max)
    if market_cap_min is not None:
        out["market_cap_min"] = float(market_cap_min)
    if market_cap_max is not None:
        out["market_cap_max"] = float(market_cap_max)
    if pe_max is not None:
        out["pe_max"] = float(pe_max)
    return out


async def rank_flow(
    scope: str = SCOPE_INDUSTRY,
    *,
    days: int | None = 1,
    start: date | str | None = None,
    end: date | str | None = None,
    top_n: int = 20,
    price_min: float | None = None,
    price_max: float | None = None,
    market_cap_min: float | None = None,
    market_cap_max: float | None = None,
    pe_max: float | None = None,
) -> dict[str, Any]:
    scope = (scope or SCOPE_INDUSTRY).strip().lower()
    if scope not in (SCOPE_INDUSTRY, SCOPE_BOARD, SCOPE_STOCK):
        return {"ok": False, "error": f"scope must be industry|board|stock, got {scope}"}
    top_n = max(1, min(int(top_n or 20), 2000))

    # Snapshot filters only apply to stock scope
    if scope != SCOPE_STOCK:
        price_min = price_max = market_cap_min = market_cap_max = pe_max = None
    filters_applied = _rank_filters_applied(
        price_min=price_min,
        price_max=price_max,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
        pe_max=pe_max,
    )
    cap_min_yuan = _cap_filter_to_yuan(market_cap_min)
    cap_max_yuan = _cap_filter_to_yuan(market_cap_max)

    start_d = parse_iso_date(start, field="start") if start not in (None, "") else None
    end_d = parse_iso_date(end, field="end") if end not in (None, "") else None
    use_range = start_d is not None or end_d is not None
    if use_range and (start_d is None or end_d is None):
        return {"ok": False, "error": "start and end are both required for range mode"}
    if use_range:
        assert start_d is not None and end_d is not None
        try:
            _validate_range(start_d, end_d)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        days_out: int | None = None
    else:
        days_out = int(days or 1)
        if days_out not in (1, 3, 5, 10):
            days_out = 1

    snap_by_key: dict[str, dict[str, Any]] = {}
    factory = get_session_factory()
    async with factory() as db:
        latest = (
            await db.execute(
                select(func.max(CapitalFlow.trade_date)).where(CapitalFlow.scope == scope)
            )
        ).scalar_one_or_none()
        if latest is None:
            return {
                "ok": True,
                "scope": scope,
                "days": days_out,
                "start": start_d.isoformat() if start_d else None,
                "end": end_d.isoformat() if end_d else None,
                "items": [],
                "top": [],
                "bottom": [],
                "real_coverage": 0.0,
                "estimate_ratio": 1.0,
                "has_estimate": True,
                "data_asof": None,
                "real_since": None,
                "note": "暂无资金流数据",
                "filters_applied": filters_applied,
                "granularity": "daily",
            }

        if use_range:
            assert start_d is not None and end_d is not None
            date_rows = (
                await db.execute(
                    select(CapitalFlow.trade_date)
                    .where(
                        CapitalFlow.scope == scope,
                        CapitalFlow.trade_date >= start_d,
                        CapitalFlow.trade_date <= end_d,
                    )
                    .distinct()
                    .order_by(CapitalFlow.trade_date.asc())
                )
            ).all()
            dates = [r[0] for r in date_rows]
        else:
            assert days_out is not None
            date_rows = (
                await db.execute(
                    select(CapitalFlow.trade_date)
                    .where(CapitalFlow.scope == scope, CapitalFlow.trade_date <= latest)
                    .distinct()
                    .order_by(CapitalFlow.trade_date.desc())
                    .limit(days_out)
                )
            ).all()
            dates = [r[0] for r in date_rows]

        if not dates:
            return {
                "ok": True,
                "scope": scope,
                "days": days_out,
                "start": start_d.isoformat() if start_d else None,
                "end": end_d.isoformat() if end_d else None,
                "items": [],
                "top": [],
                "bottom": [],
                "data_asof": None,
                "estimate_ratio": 1.0,
                "real_coverage": 0.0,
                "has_estimate": True,
                "real_since": await resolve_real_since(),
                "filters_applied": filters_applied,
                "granularity": "daily",
            }

        if scope == SCOPE_STOCK:
            stmt = (
                select(
                    CapitalFlow,
                    StockSnapshot.latest,
                    StockSnapshot.total_market_cap,
                    StockSnapshot.pe,
                    StockSnapshot.pb,
                    StockSnapshot.snapshot_time,
                    StockSnapshot.name,
                )
                .select_from(CapitalFlow)
                .outerjoin(StockSnapshot, StockSnapshot.symbol == CapitalFlow.scope_key)
                .where(CapitalFlow.scope == scope, CapitalFlow.trade_date.in_(dates))
            )
            if price_min is not None:
                stmt = stmt.where(StockSnapshot.latest >= float(price_min))
            if price_max is not None:
                stmt = stmt.where(StockSnapshot.latest <= float(price_max))
            if cap_min_yuan is not None:
                stmt = stmt.where(StockSnapshot.total_market_cap >= float(cap_min_yuan))
            if cap_max_yuan is not None:
                stmt = stmt.where(StockSnapshot.total_market_cap <= float(cap_max_yuan))
            if pe_max is not None:
                stmt = stmt.where(StockSnapshot.pe.is_not(None), StockSnapshot.pe <= float(pe_max))
            joined = (await db.execute(stmt)).all()
            rows = []
            for cf, close, tmv, pe, pb, snap_t, name in joined:
                rows.append(cf)
                if cf.scope_key not in snap_by_key:
                    snap_by_key[cf.scope_key] = {
                        "latest_close": close,
                        "total_market_cap": tmv,
                        "pe": pe,
                        "pb": pb,
                        "snapshot_time": snap_t.isoformat() if snap_t else None,
                        "name": name or "",
                    }
        else:
            rows = (
                await db.execute(
                    select(CapitalFlow).where(
                        CapitalFlow.scope == scope, CapitalFlow.trade_date.in_(dates)
                    )
                )
            ).scalars().all()

    agg: dict[str, dict[str, Any]] = {}
    method_hits = 0
    total_hits = 0
    est_hits = 0
    for r in rows:
        a = agg.setdefault(
            r.scope_key,
            {
                "scope_key": r.scope_key,
                "net_inflow": 0.0,
                "est_net_inflow": 0.0,
                "amount": 0.0,
                "methods": set(),
            },
        )
        a["net_inflow"] += float(r.net_inflow)
        a["est_net_inflow"] += float(r.est_net_inflow or 0)
        a["amount"] += float(r.amount or 0)
        a["methods"].add(r.method)
        total_hits += 1
        if r.method in _REAL_METHODS:
            method_hits += 1
        if r.method == METHOD_EST:
            est_hits += 1

    items = sorted(agg.values(), key=lambda x: float(x["net_inflow"]), reverse=True)
    top = items[:top_n]
    bottom = list(reversed(items[-top_n:])) if len(items) > top_n else list(reversed(items))
    coverage = (method_hits / total_hits) if total_hits else 0.0
    estimate_ratio = (est_hits / total_hits) if total_hits else 1.0
    has_est = estimate_ratio > 0 or any(METHOD_EST in (it["methods"] or set()) for it in items)
    for it in top + bottom:
        methods = set(it["methods"])
        it["methods"] = sorted(methods)
        it["has_estimate"] = METHOD_EST in methods
        it["method_label"] = _method_label(methods)
        amt = float(it["amount"] or 0)
        it["inflow_amount_ratio"] = (float(it["net_inflow"]) / amt) if amt > 0 else None
        net_v = float(it["net_inflow"])
        est_v = float(it.get("est_net_inflow") or 0)
        it["caliber_split"] = bool(net_v and est_v and (net_v * est_v) < 0)
        snap = snap_by_key.get(str(it["scope_key"])) if scope == SCOPE_STOCK else None
        if snap:
            it["latest_close"] = snap.get("latest_close")
            it["total_market_cap"] = snap.get("total_market_cap")
            it["pe"] = snap.get("pe")
            it["pb"] = snap.get("pb")
            it["snapshot_time"] = snap.get("snapshot_time")
            if snap.get("name"):
                it.setdefault("name", snap["name"])
            tmv = snap.get("total_market_cap")
            it["total_market_cap_yi"] = (
                round(float(tmv) / 1e8, 2) if tmv is not None else None
            )

    trade_dates_sorted = sorted(dates)
    filt_note = ""
    if filters_applied:
        parts = [f"{k}={v:g}" for k, v in filters_applied.items()]
        filt_note = f"；已应用过滤 {', '.join(parts)}"
    return {
        "ok": True,
        "scope": scope,
        "days": days_out if not use_range else len(trade_dates_sorted),
        "start": (start_d or min(trade_dates_sorted)).isoformat() if trade_dates_sorted else None,
        "end": (end_d or max(trade_dates_sorted)).isoformat() if trade_dates_sorted else None,
        "trade_dates": [d.isoformat() for d in trade_dates_sorted],
        "data_asof": max(dates).isoformat() if dates else None,
        "top": top,
        "bottom": bottom,
        "items": top,  # alias for UI
        "real_coverage": coverage,
        "estimate_ratio": estimate_ratio,
        "has_estimate": has_est,
        "real_since": await resolve_real_since(),
        "filters_applied": filters_applied,
        "note": (
            f"真实源覆盖率 {coverage:.0%}；估算行占比 {estimate_ratio:.0%}；含估算值（量价估算，非主力净流入）"
            if has_est
            else f"真实源覆盖率 {coverage:.0%}；估算行占比 {estimate_ratio:.0%}"
        )
        + filt_note,
        "granularity": "daily",
    }


async def cumulative_flow(
    scope: str,
    keys: list[str] | str,
    *,
    start: date | str,
    end: date | str,
) -> dict[str, Any]:
    """Daily cumulative net_inflow series for up to MAX_CUMULATIVE_KEYS keys."""
    scope = (scope or "").strip().lower()
    if scope not in (SCOPE_INDUSTRY, SCOPE_BOARD, SCOPE_STOCK, SCOPE_MARKET):
        return {"ok": False, "error": f"scope must be industry|board|stock|market, got {scope}"}

    if isinstance(keys, str):
        key_list = [k.strip() for k in keys.split(",") if k.strip()]
    else:
        key_list = [str(k).strip() for k in (keys or []) if str(k).strip()]

    if scope == SCOPE_MARKET:
        key_list = [MARKET_KEY]
    elif not key_list:
        return {"ok": False, "error": "keys required"}
    if len(key_list) > MAX_CUMULATIVE_KEYS:
        return {
            "ok": False,
            "error": f"keys at most {MAX_CUMULATIVE_KEYS}, got {len(key_list)}",
            "code": "keys_limit",
        }

    if scope == SCOPE_STOCK:
        key_list = [normalize_symbol(k) for k in key_list]

    try:
        start_d = parse_iso_date(start, field="start")
        end_d = parse_iso_date(end, field="end")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if start_d is None or end_d is None:
        return {"ok": False, "error": "start and end are required"}
    try:
        _validate_range(start_d, end_d)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(CapitalFlow)
                .where(
                    CapitalFlow.scope == scope,
                    CapitalFlow.scope_key.in_(key_list),
                    CapitalFlow.trade_date >= start_d,
                    CapitalFlow.trade_date <= end_d,
                )
                .order_by(CapitalFlow.scope_key.asc(), CapitalFlow.trade_date.asc())
            )
        ).scalars().all()

    by_key: dict[str, list[CapitalFlow]] = {k: [] for k in key_list}
    dist: dict[str, int] = {}
    for r in rows:
        by_key.setdefault(r.scope_key, []).append(r)
        dist[r.method] = dist.get(r.method, 0) + 1

    series_items: list[dict[str, Any]] = []
    for key in key_list:
        cum = 0.0
        points: list[dict[str, Any]] = []
        for r in by_key.get(key, []):
            cum += float(r.net_inflow)
            points.append(
                {
                    "trade_date": r.trade_date.isoformat(),
                    "net_inflow": float(r.net_inflow),
                    "cumulative": cum,
                    "amount": r.amount,
                    "method": r.method,
                }
            )
        series_items.append({"key": key, "points": points})

    estimate_ratio = _estimate_ratio_from_dist(dist)
    return {
        "ok": True,
        "scope": scope,
        "keys": key_list,
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "items": series_items,
        "estimate_ratio": estimate_ratio,
        "has_estimate": estimate_ratio > 0,
        "real_since": await resolve_real_since(),
        "method_dist": dist,
        "granularity": "daily",
    }


async def market_trend(*, days: int = 20) -> dict[str, Any]:
    days = max(1, min(int(days or 20), 250))
    factory = get_session_factory()
    async with factory() as db:
        market_rows = (
            await db.execute(
                select(CapitalFlow)
                .where(CapitalFlow.scope == SCOPE_MARKET, CapitalFlow.scope_key == MARKET_KEY)
                .order_by(CapitalFlow.trade_date.desc())
                .limit(days)
            )
        ).scalars().all()
        external_rows = (
            await db.execute(
                select(CapitalFlow)
                .where(CapitalFlow.scope == SCOPE_EXTERNAL, CapitalFlow.scope_key == EXTERNAL_KEY)
                .order_by(CapitalFlow.trade_date.desc())
                .limit(days)
            )
        ).scalars().all()
    market_rows = list(reversed(market_rows))
    external_rows = list(reversed(external_rows))
    ext_by_date = {r.trade_date: r for r in external_rows}
    series: list[dict[str, Any]] = []
    dist: dict[str, int] = {}
    for m in market_rows:
        e = ext_by_date.get(m.trade_date)
        label = (e.meta or {}).get("label") if e else None
        dist[m.method] = dist.get(m.method, 0) + 1
        series.append(
            {
                "trade_date": m.trade_date.isoformat(),
                "market_net_inflow": m.net_inflow,
                "market_amount": m.amount,
                "est_net_inflow": m.est_net_inflow,
                "method": m.method,
                "external_label": label,
                "amount_ma5": (e.meta or {}).get("amount_ma5") if e else None,
                "amount_deviation": (e.meta or {}).get("amount_deviation") if e else None,
            }
        )
    has_est = any(s.get("method") == METHOD_EST for s in series)
    latest = series[-1] if series else None
    return {
        "ok": True,
        "days": days,
        "series": series,
        "latest": latest,
        "has_estimate": has_est,
        "estimate_ratio": _estimate_ratio_from_dist(dist),
        "data_asof": latest["trade_date"] if latest else None,
        "real_since": await resolve_real_since(),
        "granularity": "daily",
    }
