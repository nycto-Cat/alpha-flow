"""Stock vs index instrument registry — resolves A-share code ambiguity.

Dual-use codes (e.g. 000688 = 国城矿业 stock + 科创50 index) must not cross wires:
stock tools always resolve to the listed stock; index tools require explicit intent.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_CACHE_PATH = Path("data/cache/instrument_registry.json")
_STATE: dict[str, Any] = {
    "stocks": {},  # code -> {name, market}
    "indices": {},  # code -> {name, market, aliases}
    "updated_at": None,
}

# Well-known stocks that share codes with indices (bootstrap)
_STOCK_BOOTSTRAP: dict[str, dict[str, Any]] = {
    "000688": {"name": "国城矿业", "market": "sz"},
    "000001": {"name": "平安银行", "market": "sz"},
}

# Well-known indices (bootstrap before first refresh)
_INDEX_BOOTSTRAP: dict[str, dict[str, Any]] = {
    "000001": {"name": "上证指数", "market": "sh", "aliases": ["上证指数", "上证综指", "沪指"]},
    "399001": {"name": "深证成指", "market": "sz", "aliases": ["深证成指", "深成指", "深证指数"]},
    "399006": {"name": "创业板指", "market": "sz", "aliases": ["创业板指", "创业板指数", "创指"]},
    "000688": {"name": "科创50", "market": "sh", "aliases": ["科创50", "科创板50", "科创指数"]},
    "000300": {"name": "沪深300", "market": "sh", "aliases": ["沪深300", "沪深 300"]},
    "000905": {"name": "中证500", "market": "sh", "aliases": ["中证500", "中证 500"]},
    "000852": {"name": "中证1000", "market": "sh", "aliases": ["中证1000", "中证 1000"]},
    "000016": {"name": "上证50", "market": "sh", "aliases": ["上证50"]},
    "399303": {"name": "国证2000", "market": "sz", "aliases": ["国证2000"]},
}

Kind = Literal["stock", "index"]


def _norm_code(symbol: str) -> str:
    s = (symbol or "").strip().upper()
    s = s.replace(".SH", "").replace(".SZ", "").replace(".BJ", "")
    if s.startswith(("SH", "SZ", "BJ", "INDEX:")):
        if s.startswith("INDEX:"):
            s = s[6:]
        elif len(s) >= 8:
            s = s[2:]
    m = re.search(r"(\d{6})", s)
    return m.group(1) if m else s.strip()


def _load_disk() -> None:
    if not _CACHE_PATH.exists():
        return
    try:
        raw = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
        with _LOCK:
            _STATE["stocks"] = raw.get("stocks") or {}
            _STATE["indices"] = raw.get("indices") or {}
            _STATE["updated_at"] = raw.get("updated_at")
    except Exception as exc:  # noqa: BLE001
        logger.info("instrument registry load soft-fail: %s", exc)


def _save_disk() -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            payload = {
                "stocks": _STATE["stocks"],
                "indices": _STATE["indices"],
                "updated_at": _STATE["updated_at"],
            }
        _CACHE_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.info("instrument registry save soft-fail: %s", exc)


def ensure_bootstrap() -> None:
    with _LOCK:
        if not _STATE["indices"]:
            _STATE["indices"] = {k: dict(v) for k, v in _INDEX_BOOTSTRAP.items()}
        else:
            for k, v in _INDEX_BOOTSTRAP.items():
                _STATE["indices"].setdefault(k, dict(v))
        for k, v in _STOCK_BOOTSTRAP.items():
            _STATE["stocks"].setdefault(k, dict(v))


_load_disk()
ensure_bootstrap()


def refresh_from_akshare(*, force: bool = False) -> dict[str, Any]:
    """Rebuild stock/index maps from akshare lists (call from snapshot job)."""
    import akshare as ak

    ensure_bootstrap()
    stocks: dict[str, dict[str, Any]] = {}
    indices: dict[str, dict[str, Any]] = {k: dict(v) for k, v in _INDEX_BOOTSTRAP.items()}

    try:
        # Prefer spot board codes already in memory / EM list
        from server.plugins import akshare_bridge as bridge

        try:
            df = bridge._get_spot_board()  # noqa: SLF001
            if df is not None and not df.empty:
                code_col = "代码" if "代码" in df.columns else df.columns[0]
                name_col = "名称" if "名称" in df.columns else None
                for _, row in df.iterrows():
                    code = _norm_code(str(row[code_col]))
                    if not re.fullmatch(r"\d{6}", code):
                        continue
                    name = str(row[name_col]).strip() if name_col else code
                    market = "sh" if code.startswith(("5", "6", "9")) else (
                        "bj" if code.startswith(("4", "8")) else "sz"
                    )
                    stocks[code] = {"name": name, "market": market}
        except Exception as exc:  # noqa: BLE001
            logger.info("registry spot board soft-fail: %s", exc)

        if force or len(stocks) < 1000:
            try:
                info = ak.stock_info_a_code_name()
                if info is not None and not info.empty:
                    ccol = "code" if "code" in info.columns else info.columns[0]
                    ncol = "name" if "name" in info.columns else info.columns[1]
                    for _, row in info.iterrows():
                        code = _norm_code(str(row[ccol]))
                        if not re.fullmatch(r"\d{6}", code):
                            continue
                        name = str(row[ncol]).strip()
                        market = "sh" if code.startswith(("5", "6", "9")) else (
                            "bj" if code.startswith(("4", "8")) else "sz"
                        )
                        entry: dict[str, Any] = {"name": name, "market": market}
                        for cand in ("list_date", "listing_date", "上市日期", "上市时间"):
                            if cand in info.columns:
                                ld = str(row[cand]).strip()
                                if ld and ld not in {"nan", "None", "-"}:
                                    entry["list_date"] = ld[:10].replace("/", "-")
                                break
                        stocks[code] = entry
            except Exception as exc:  # noqa: BLE001
                logger.info("registry stock_info soft-fail: %s", exc)

        try:
            idx = ak.stock_zh_index_spot_em()
            if idx is not None and not idx.empty:
                ccol = "代码" if "代码" in idx.columns else idx.columns[0]
                ncol = "名称" if "名称" in idx.columns else idx.columns[1]
                for _, row in idx.iterrows():
                    code = _norm_code(str(row[ccol]))
                    if not re.fullmatch(r"\d{6}", code):
                        continue
                    name = str(row[ncol]).strip()
                    prev = indices.get(code) or {}
                    aliases = list(prev.get("aliases") or [])
                    if name and name not in aliases:
                        aliases.append(name)
                    market = prev.get("market") or (
                        "sh" if code.startswith(("0", "5", "6", "9")) and not code.startswith("399") else "sz"
                    )
                    if code.startswith("399"):
                        market = "sz"
                    indices[code] = {"name": name or prev.get("name") or code, "market": market, "aliases": aliases}
        except Exception as exc:  # noqa: BLE001
            logger.info("registry index spot soft-fail: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("instrument registry refresh failed: %s", exc)
        return {"ok": False, "error": str(exc)}

    with _LOCK:
        if stocks:
            _STATE["stocks"] = stocks
        if indices:
            _STATE["indices"] = indices
        _STATE["updated_at"] = time.time()
    _save_disk()
    return {
        "ok": True,
        "stocks": len(_STATE["stocks"]),
        "indices": len(_STATE["indices"]),
    }


def stock_name(code: str) -> str | None:
    ensure_bootstrap()
    with _LOCK:
        row = _STATE["stocks"].get(_norm_code(code))
    return (row or {}).get("name")


def _parse_list_date(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    s = str(raw).strip()[:10].replace("/", "-")
    if len(s) >= 8 and s.replace("-", "").isdigit():
        digits = s.replace("-", "")[:8]
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
        except ValueError:
            return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def stock_list_date(code: str) -> date | None:
    """IPO / list date when known in registry (optional)."""
    ensure_bootstrap()
    with _LOCK:
        row = _STATE["stocks"].get(_norm_code(code))
    if not row:
        return None
    return _parse_list_date(row.get("list_date"))


def set_stock_list_date(code: str, list_date: date | str) -> None:
    """Update / inject list_date into registry (tests + soft enrich)."""
    ensure_bootstrap()
    c = _norm_code(code)
    parsed = _parse_list_date(list_date)
    if not parsed:
        return
    with _LOCK:
        row = dict(_STATE["stocks"].get(c) or {"name": c, "market": ""})
        row["list_date"] = parsed.isoformat()
        _STATE["stocks"][c] = row
    _save_disk()


def index_name(code: str) -> str | None:
    ensure_bootstrap()
    with _LOCK:
        row = _STATE["indices"].get(_norm_code(code))
    return (row or {}).get("name")


def is_known_stock(code: str) -> bool:
    with _LOCK:
        return _norm_code(code) in _STATE["stocks"]


def is_known_index(code: str) -> bool:
    with _LOCK:
        return _norm_code(code) in _STATE["indices"]


def is_index_only(code: str) -> bool:
    """True when code is an index and has no listed stock with the same code.

    Pure indices (399001 深证成指, 399006 创业板指, …) have no corporate financials.
    Dual-use codes (000001 平安银行 / 上证指数) remain eligible for stock financials.
    """
    ensure_bootstrap()
    c = _norm_code(code)
    if not re.fullmatch(r"\d{6}", c):
        return False
    with _LOCK:
        index = _STATE["indices"].get(c)
        stock = _STATE["stocks"].get(c)
    if index and not stock:
        return True
    # SZSE index family even before registry refresh
    if c.startswith("399") and not stock:
        return True
    return False


def financials_reject_reason(symbol: str) -> str | None:
    """If symbol cannot have stock financials, return a human-readable reason."""
    ensure_bootstrap()
    raw = (symbol or "").strip()
    if not raw:
        return "缺少股票代码"
    if raw.lower().startswith("index:") or raw.startswith("指数:"):
        code = _norm_code(raw.split(":", 1)[-1])
        name = index_name(code) or code
        return f"{code}（{name}）声明为指数，无个股财报；请换股票代码或用 query_index"
    # Chinese index alias
    with _LOCK:
        for c, meta in _STATE["indices"].items():
            aliases = [meta.get("name"), *(meta.get("aliases") or [])]
            if raw in {a for a in aliases if a}:
                return (
                    f"「{raw}」是指数（{c}），无个股财报；"
                    f"请换股票代码或用 query_index"
                )
    code = _norm_code(raw)
    if is_index_only(code):
        name = index_name(code) or code
        return f"{code}（{name}）是指数，无个股财报；请换股票代码或用 query_index"
    return None


def resolve_stock(symbol: str) -> dict[str, Any]:
    """Force stock interpretation for stock tools (000688 → 国城矿业 / sz)."""
    ensure_bootstrap()
    raw = (symbol or "").strip()
    if raw.lower().startswith("index:") or raw.startswith("指数:"):
        raise ValueError(
            f"代码歧义：`{raw}` 声明为指数，不能用于股票工具；请改用 query_index"
        )
    # Chinese index alias mistakenly passed to stock tool
    for code, meta in list(_STATE["indices"].items()):
        aliases = [meta.get("name"), *(meta.get("aliases") or [])]
        if raw in {a for a in aliases if a}:
            raise ValueError(
                f"代码歧义：`{raw}` 是指数名称，请调用 query_index（如 index:{code}）"
            )
    code = _norm_code(raw)
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError(f"无效股票代码：{symbol}")
    with _LOCK:
        stock = _STATE["stocks"].get(code)
        index = _STATE["indices"].get(code)
    market = (stock or {}).get("market")
    if not market:
        market = "sh" if code.startswith(("5", "6", "9")) else (
            "bj" if code.startswith(("4", "8")) else "sz"
        )
    name = (stock or {}).get("name")
    return {
        "code": code,
        "name": name,
        "market": market,
        "prefixed": f"{market}{code}",
        "also_index": bool(index),
        "index_name": (index or {}).get("name"),
    }


def resolve_index(symbol: str) -> dict[str, Any]:
    """Index tools: require alias / index:CODE — bare dual-use codes rejected."""
    ensure_bootstrap()
    raw = (symbol or "").strip()
    explicit = False
    code = ""
    if raw.lower().startswith("index:"):
        explicit = True
        code = _norm_code(raw[6:])
    elif raw.startswith("指数:"):
        explicit = True
        code = _norm_code(raw[3:])
    else:
        # alias match
        with _LOCK:
            for c, meta in _STATE["indices"].items():
                aliases = [meta.get("name"), *(meta.get("aliases") or [])]
                if raw in {a for a in aliases if a}:
                    return {
                        "code": c,
                        "name": meta.get("name"),
                        "market": meta.get("market") or "sh",
                        "prefixed": f"{meta.get('market') or 'sh'}{c}",
                        "explicit": True,
                    }
        code = _norm_code(raw)

    if not re.fullmatch(r"\d{6}", code):
        raise ValueError(f"无效指数代码：{symbol}（请用「科创50」或 index:000688）")

    with _LOCK:
        index = _STATE["indices"].get(code)
        stock = _STATE["stocks"].get(code)

    if stock and index and not explicit:
        raise ValueError(
            f"代码歧义：{code} 既是股票「{stock.get('name')}」也是指数「{index.get('name')}」；"
            f"查指数请写 index:{code} 或「{index.get('name')}」，查股票请直接用股票工具"
        )
    if not index and not explicit:
        # unknown bare code — still ambiguous with stocks
        if stock:
            raise ValueError(
                f"代码歧义：{code} 命中股票「{stock.get('name')}」而非指数；"
                f"查指数请写 index:{code} 或中文指数名"
            )
        raise ValueError(f"未知指数：{symbol}（请用中文名或 index:代码）")

    meta = index or {"name": code, "market": "sh" if code.startswith("0") and not code.startswith("399") else "sz"}
    market = meta.get("market") or "sh"
    return {
        "code": code,
        "name": meta.get("name"),
        "market": market,
        "prefixed": f"{market}{code}",
        "explicit": explicit,
    }


def assert_name_matches_stock(
    *,
    code: str,
    got_name: str | None,
    expected_name: str | None = None,
) -> None:
    """Raise if quote/news name looks like an index or contradicts registry stock name."""
    ensure_bootstrap()
    code = _norm_code(code)
    got = (got_name or "").strip()
    with _LOCK:
        stock = _STATE["stocks"].get(code) or {}
        index = _STATE["indices"].get(code) or {}
    expected = (expected_name or stock.get("name") or "").strip()
    idx_name = (index.get("name") or "").strip()

    if not got:
        return
    # Clear index contamination
    if idx_name and (got == idx_name or (idx_name in got and (not expected or expected not in got))):
        raise ValueError(
            f"代码歧义：{code} 命中指数「{idx_name}」而非股票"
            + (f"「{expected}」" if expected else "")
        )
    if "指数" in got and expected and expected not in got and "指数" not in expected:
        raise ValueError(f"代码歧义：{code} 返回名称「{got}」像指数，期望股票「{expected}」")
    if expected and got != expected:
        # Soft: allow ST prefix / whitespace variants
        def _strip(n: str) -> str:
            return re.sub(r"^(ST|\*ST|SST|PT)+", "", n.replace(" ", "")).strip()

        if _strip(got) != _strip(expected) and expected not in got and got not in expected:
            # Only hard-fail when also looks like known index name
            aliases = set(index.get("aliases") or [])
            if got in aliases or got == idx_name:
                raise ValueError(
                    f"代码歧义：{code} 命中指数「{got}」而非股票「{expected}」"
                )
