"""Ensure Qlib has HS300 benchmark bins + csi300 instruments file."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from server.market.qlib_const import HS300_AK, HS300_QLIB

logger = logging.getLogger(__name__)


def _data_dir():
    from server.plugins.qlib_bridge import data_dir

    return data_dir()


def _ensure_qlib_init(*, force: bool = False):
    from server.plugins.qlib_bridge import ensure_qlib_init

    return ensure_qlib_init(force=force)


def _read_calendar(root: Path) -> list[pd.Timestamp]:
    path = root / "calendars" / "day.txt"
    if not path.is_file():
        return []
    out: list[pd.Timestamp] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        s = ln.strip()[:10]
        if not s:
            continue
        try:
            out.append(pd.Timestamp(s))
        except ValueError:
            continue
    return out


def _code_to_qlib(code: str) -> str:
    c = "".join(ch for ch in str(code) if ch.isdigit()).zfill(6)
    if c.startswith(("5", "6", "9")):
        return f"SH{c}"
    return f"SZ{c}"


def _write_field_bin(
    features_dir: Path,
    field: str,
    values: np.ndarray,
    *,
    start_index: int,
    freq: str = "day",
) -> None:
    features_dir.mkdir(parents=True, exist_ok=True)
    path = features_dir / f"{field.lower()}.{freq}.bin"
    payload = np.hstack([np.array([float(start_index)], dtype="<f"), values.astype("<f")])
    payload.astype("<f").tofile(str(path.resolve()))


def ensure_hs300_benchmark(*, force: bool = False) -> dict[str, Any]:
    """Fetch 沪深300 via akshare and dump close/open/high/low/volume bins if missing."""
    ok, msg = _ensure_qlib_init()
    if not ok:
        return {"ok": False, "error": msg}
    root = _data_dir()
    if root is None:
        return {"ok": False, "error": "QLIB_DATA_DIR 未配置"}
    feat_dir = root / "features" / "sh000300"
    close_bin = feat_dir / "close.day.bin"
    if close_bin.is_file() and close_bin.stat().st_size > 16 and not force:
        return {"ok": True, "cached": True, "symbol": HS300_QLIB}

    calendar = _read_calendar(root)
    if not calendar:
        return {"ok": False, "error": "calendars/day.txt 缺失"}

    try:
        import akshare as ak

        raw = ak.stock_zh_index_daily(symbol=HS300_AK)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"拉取沪深300失败: {exc}"}

    if raw is None or raw.empty:
        return {"ok": False, "error": "沪深300行情为空"}

    df = raw.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    cal_index = pd.DatetimeIndex(calendar)
    aligned = df.reindex(cal_index)
    # forward-fill sparse holidays already excluded from calendar; keep NaN for missing early history
    # Find first valid close
    close = aligned["close"].astype(float)
    if close.notna().sum() < 10:
        return {"ok": False, "error": "沪深300与日历对齐后有效点过少"}

    first_valid = int(np.argmax(close.notna().to_numpy()))
    # Dump only from first_valid to end (qlib bin start index = calendar offset)
    slice_df = aligned.iloc[first_valid:]
    fields = {
        "open": slice_df["open"].astype(float).to_numpy(),
        "high": slice_df["high"].astype(float).to_numpy(),
        "low": slice_df["low"].astype(float).to_numpy(),
        "close": slice_df["close"].astype(float).to_numpy(),
        "volume": slice_df["volume"].astype(float).to_numpy(),
        "factor": np.ones(len(slice_df), dtype="<f"),
    }
    for name, vals in fields.items():
        # NaN → keep as nan; qlib warns but accepts
        _write_field_bin(feat_dir, name, vals, start_index=first_valid)

    # Ensure listed in all.txt
    inst_path = root / "instruments" / "all.txt"
    line = f"{HS300_QLIB}\t{calendar[0].date().isoformat()}\t{calendar[-1].date().isoformat()}"
    if inst_path.is_file():
        text = inst_path.read_text(encoding="utf-8")
        if HS300_QLIB not in text and "sh000300" not in text.lower():
            with inst_path.open("a", encoding="utf-8") as fp:
                fp.write("\n" + line + "\n")
    else:
        inst_path.parent.mkdir(parents=True, exist_ok=True)
        inst_path.write_text(line + "\n", encoding="utf-8")

    # Force re-init so provider picks up new bins
    _ensure_qlib_init(force=True)
    return {
        "ok": True,
        "cached": False,
        "symbol": HS300_QLIB,
        "points": int(close.notna().sum()),
        "start_index": first_valid,
    }


def ensure_csi300_instruments(*, force: bool = False) -> dict[str, Any]:
    """Write instruments/csi300.txt from中证成分 if missing."""
    root = _data_dir()
    if root is None:
        return {"ok": False, "error": "QLIB_DATA_DIR 未配置", "instruments": []}
    path = root / "instruments" / "csi300.txt"
    if path.is_file() and path.stat().st_size > 32 and not force:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return {"ok": True, "cached": True, "count": len(lines), "instruments": []}

    calendar = _read_calendar(root)
    if not calendar:
        return {"ok": False, "error": "calendars/day.txt 缺失", "instruments": []}
    start_s = calendar[0].date().isoformat()
    end_s = calendar[-1].date().isoformat()

    codes: list[str] = []
    try:
        from server.market.qlib_pipeline import resolve_universe

        codes = resolve_universe("csi300")
    except Exception as exc:  # noqa: BLE001
        logger.warning("resolve_universe csi300 soft-fail: %s", exc)

    qlib_syms = sorted({_code_to_qlib(c) for c in codes if c})
    # Keep only symbols that have feature dirs
    feat_root = root / "features"
    present = [s for s in qlib_syms if (feat_root / s.lower()).is_dir()]
    if len(present) < 30:
        # Fall back: sample from all.txt liquid names already present
        all_path = root / "instruments" / "all.txt"
        if all_path.is_file():
            for ln in all_path.read_text(encoding="utf-8").splitlines():
                sym = ln.split("\t")[0].strip().upper()
                if sym and sym != HS300_QLIB and (feat_root / sym.lower()).is_dir():
                    present.append(sym)
                if len(present) >= 300:
                    break
        present = sorted(set(present))[:300]

    if not present:
        return {"ok": False, "error": "无法构建 csi300 成分列表", "instruments": []}

    body = "\n".join(f"{s}\t{start_s}\t{end_s}" for s in present) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    _ensure_qlib_init(force=True)
    return {"ok": True, "cached": False, "count": len(present), "instruments": present[:20]}


def resolve_backtest_instruments(universe: str = "csi300") -> list[str]:
    """Return qlib instrument ids for backtest exchange codes=."""
    ok, msg = _ensure_qlib_init()
    if not ok:
        raise RuntimeError(msg)
    from qlib.data import D

    u = (universe or "csi300").strip().lower()
    if u in ("csi300", "hs300", "300"):
        ensure_csi300_instruments()
        try:
            lst = list(D.list_instruments(D.instruments("csi300"), as_list=True))
            if len(lst) >= 30:
                return [str(x) for x in lst]
        except Exception as exc:  # noqa: BLE001
            logger.info("csi300 list_instruments soft-fail: %s", exc)
    if u in ("all", "csiall"):
        return [str(x) for x in D.list_instruments(D.instruments("all"), as_list=True)]
    # Named or explicit — try D then fallback all
    try:
        return [str(x) for x in D.list_instruments(D.instruments(u), as_list=True)]
    except Exception:
        return [str(x) for x in D.list_instruments(D.instruments("all"), as_list=True)]


def coverage_bounds() -> tuple[date | None, date | None]:
    from server.plugins.qlib_bridge import calendar_coverage

    return calendar_coverage()
