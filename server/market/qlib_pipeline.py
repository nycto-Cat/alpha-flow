"""Qlib dataset build/update pipeline: akshare multi-source → CSV staging → binary dump."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

META_NAME = ".alphaflow_qlib_meta.json"
INCLUDE_FIELDS = "open,high,low,close,volume,amount,vwap,factor"
DEFAULT_START = "2008-01-01"
_UPDATE_LOCK = threading.Lock()
_UPDATE_LOCK_PATH: Path | None = None
SOURCE_LABELS = {
    "akshare.kline.em": "东财",
    "akshare.kline.tx": "腾讯",
    "akshare.kline.sina": "新浪",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_code(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else str(symbol).zfill(6)


def to_qlib_symbol(symbol: str) -> str:
    code = _norm_code(symbol)
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    if code.startswith(("4", "8")):
        return f"bj{code}"
    return f"sz{code}"


def qlib_data_root() -> Path:
    from server.config import get_settings
    import os

    raw = (get_settings().qlib_data_dir or os.environ.get("QLIB_DATA_DIR") or "").strip()
    if not raw:
        raise RuntimeError("QLIB_DATA_DIR 未配置")
    return Path(raw)


def staging_dir(root: Path | None = None) -> Path:
    base = root or qlib_data_root()
    # Keep staging beside target so rebuild can reuse checkpoints
    return base.parent / f"{base.name}.csv_staging"


def meta_path(root: Path | None = None) -> Path:
    return (root or qlib_data_root()) / META_NAME


def read_meta(root: Path | None = None) -> dict[str, Any]:
    path = meta_path(root)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def write_meta(payload: dict[str, Any], root: Path | None = None) -> None:
    target = root or qlib_data_root()
    target.mkdir(parents=True, exist_ok=True)
    data = {**read_meta(target), **payload, "updated_at": _now_iso()}
    meta_path(target).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def source_display(tag: str | None) -> str:
    if not tag:
        return "未知"
    if tag in SOURCE_LABELS:
        return SOURCE_LABELS[tag]
    low = tag.lower()
    if "tx" in low or "tencent" in low:
        return "腾讯"
    if "sina" in low:
        return "新浪"
    if "em" in low or "eastmoney" in low:
        return "东财"
    return tag


def _is_retryable(exc: BaseException) -> bool:
    from server.market.errors import NoDataError, NoDataEverywhere

    if isinstance(exc, (NoDataError, NoDataEverywhere)):
        return False
    text = f"{type(exc).__name__}: {exc}".lower()
    keys = ("429", "rate", "reset", "timeout", "timed out", "connection", "proxy", "temporarily")
    return any(k in text for k in keys)


def _with_backoff(fn: Callable[[], Any], *, retries: int = 4, label: str = "") -> Any:
    delay = 1.0
    last: BaseException | None = None
    for i in range(retries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i >= retries - 1 or not _is_retryable(exc):
                raise
            sleep_s = delay + random.uniform(0, 0.4)
            logger.warning(
                "backoff %s attempt=%d sleep=%.1fs err=%s",
                label,
                i + 1,
                sleep_s,
                exc,
            )
            time.sleep(sleep_s)
            delay *= 2
    assert last is not None
    raise last


def fetch_kline_failover(
    symbol: str,
    start: str,
    end: str,
    adjust: str,
) -> tuple[list[dict[str, Any]], str]:
    """EM hist → TX hist → Sina daily (same chain as akshare_bridge.query_kline)."""
    from server.market.failover import SourceSpec, run_chain
    from server.market import symbol_sources as ss

    code = _norm_code(symbol)
    start_s = start.replace("-", "")[:8]
    end_s = end.replace("-", "")[:8]
    start_iso = f"{start_s[:4]}-{start_s[4:6]}-{start_s[6:8]}" if len(start_s) == 8 else start[:10]
    end_iso = f"{end_s[:4]}-{end_s[4:6]}-{end_s[6:8]}" if len(end_s) == 8 else end[:10]
    window = f"{start_iso}:{end_iso}"
    adj = adjust if adjust is not None else ""

    bars, tag = run_chain(
        # Shared across symbols so a dead system proxy trips EM cooldown once,
        # instead of ProxyError-logging every ticker (qlib_build:CODE:adj).
        f"qlib_kline:{adj or 'raw'}",
        [
            SourceSpec(
                "em",
                "akshare.kline.em",
                20.0,
                lambda: ss.fetch_kline_em(code, start_s, end_s, adj),
            ),
            SourceSpec(
                "tx",
                "akshare.kline.tx",
                20.0,
                lambda: ss.fetch_kline_tx(code, start_s, end_s, adj),
            ),
            SourceSpec(
                "sina",
                "akshare.kline.sina",
                25.0,
                lambda: ss.fetch_kline_sina(code, start_s, end_s, adj),
            ),
        ],
        per_source_cooldown=True,
        symbol=code,
        window=window,
    )
    return bars, tag


def bars_to_frame(bars: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(bars)
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["date", "close"]).sort_values("date")


def build_symbol_csv(
    symbol: str,
    *,
    start: str,
    end: str,
    out_path: Path,
) -> dict[str, Any]:
    """Fetch raw + qfq, write OHLCV(raw)+factor CSV. Returns stats."""
    code = _norm_code(symbol)
    qsym = to_qlib_symbol(code)

    def _raw() -> tuple[list[dict[str, Any]], str]:
        return fetch_kline_failover(code, start, end, adjust="")

    def _qfq() -> tuple[list[dict[str, Any]], str]:
        return fetch_kline_failover(code, start, end, adjust="qfq")

    raw_bars, raw_src = _with_backoff(_raw, label=f"{code}/raw")
    qfq_bars, qfq_src = _with_backoff(_qfq, label=f"{code}/qfq")
    raw_df = bars_to_frame(raw_bars)
    qfq_df = bars_to_frame(qfq_bars)
    if raw_df.empty:
        raise RuntimeError(f"{code}: empty raw bars")

    qfq_close = qfq_df.set_index("date")["close"] if not qfq_df.empty else pd.Series(dtype=float)
    rows = []
    for _, r in raw_df.iterrows():
        dt = r["date"]
        close = float(r["close"])
        qc = qfq_close.get(dt)
        if qc is None or close == 0 or (isinstance(qc, float) and qc != qc):
            factor = 1.0
        else:
            factor = float(qc) / close if abs(close) > 1e-12 else 1.0
        vol = float(r["volume"] or 0)
        amt_raw = r.get("amount") if "amount" in raw_df.columns else None
        try:
            amount = float(amt_raw) if amt_raw is not None and amt_raw == amt_raw else None
        except (TypeError, ValueError):
            amount = None
        if amount is None or amount <= 0:
            # typical price × volume fallback when 成交额 missing
            o = float(r["open"]) if r["open"] == r["open"] else close
            h = float(r["high"]) if r["high"] == r["high"] else close
            lo = float(r["low"]) if r["low"] == r["low"] else close
            amount = ((o + h + lo + close) / 4.0) * vol if vol > 0 else 0.0
        vwap = (amount / vol) if vol > 1e-12 else close
        rows.append(
            {
                "symbol": qsym,
                "date": pd.Timestamp(dt).strftime("%Y-%m-%d"),
                "open": float(r["open"]) if r["open"] == r["open"] else close,
                "high": float(r["high"]) if r["high"] == r["high"] else close,
                "low": float(r["low"]) if r["low"] == r["low"] else close,
                "close": close,
                "volume": vol,
                "amount": round(float(amount), 4),
                "vwap": round(float(vwap), 6),
                "factor": round(factor, 8),
            }
        )
    out = pd.DataFrame(rows)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".csv.part")
    out.to_csv(tmp, index=False)
    tmp.replace(out_path)
    return {
        "symbol": qsym,
        "rows": len(out),
        "raw_source": raw_src,
        "qfq_source": qfq_src,
        "start": out["date"].iloc[0] if len(out) else None,
        "end": out["date"].iloc[-1] if len(out) else None,
    }


def resolve_universe(universe: str = "all") -> list[str]:
    """Return 6-digit codes. ``csi300`` small pool; default full A from snapshots."""
    name = (universe or "all").strip().lower()
    if name in {"csi300", "hs300", "300"}:
        try:
            import akshare as ak

            df = ak.index_stock_cons_csindex(symbol="000300")
            col = "成分券代码" if "成分券代码" in df.columns else df.columns[0]
            codes = [_norm_code(c) for c in df[col].tolist()]
            codes = [c for c in codes if c.isdigit()]
            if len(codes) >= 50:
                return sorted(set(codes))
        except Exception as exc:  # noqa: BLE001
            logger.warning("csi300 universe soft-fail: %s", exc)
        # Fallback liquid names
        return [
            "600519",
            "000001",
            "000858",
            "601318",
            "600036",
            "000333",
            "300750",
            "601012",
            "002415",
            "600276",
        ]

    # Full A from stock_snapshots (sync SQL — never asyncio.run + shared asyncpg)
    try:
        from server.storage.db_sync import list_snapshot_symbols

        codes = sorted({_norm_code(s) for s in list_snapshot_symbols() if s})
        if len(codes) >= 100:
            return codes
    except Exception as exc:  # noqa: BLE001
        logger.warning("universe from snapshots failed: %s", exc)

    try:
        import akshare as ak

        df = ak.stock_info_a_code_name()
        col = "code" if "code" in df.columns else df.columns[0]
        return sorted({_norm_code(c) for c in df[col].tolist() if str(c).isdigit()})
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"无法解析股票池: {exc}") from exc


def _csv_complete(path: Path, *, end: str) -> bool:
    if not path.is_file() or path.stat().st_size < 32:
        return False
    try:
        # Read last few lines for end date checkpoint
        text = path.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
        if len(text) < 2:
            return False
        last = text[-1].split(",")
        # date is usually column index 1 (symbol,date,...)
        for cell in last[:3]:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cell.strip()):
                return cell.strip() >= end[:10]
        return False
    except Exception:  # noqa: BLE001
        return False


def stage_universe(
    symbols: list[str],
    *,
    start: str,
    end: str,
    stage: Path,
    workers: int = 8,
    skip_existing: bool = True,
) -> dict[str, Any]:
    stage.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    source_votes: dict[str, int] = {}
    ok = 0
    skipped = 0
    failed: list[str] = []

    def _one(code: str) -> None:
        nonlocal ok, skipped
        path = stage / f"{to_qlib_symbol(code)}.csv"
        if skip_existing and _csv_complete(path, end=end):
            with lock:
                skipped += 1
            return
        try:
            info = build_symbol_csv(code, start=start, end=end, out_path=path)
            with lock:
                ok += 1
                for key in (info.get("raw_source"), info.get("qfq_source")):
                    if key:
                        source_votes[str(key)] = source_votes.get(str(key), 0) + 1
            if ok % 50 == 0:
                sched_log.info("qlib stage progress ok=%d skipped=%d failed=%d", ok, skipped, len(failed))
        except Exception as exc:  # noqa: BLE001
            logger.warning("qlib stage %s failed: %s", code, exc)
            with lock:
                failed.append(f"{code}:{type(exc).__name__}")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [pool.submit(_one, c) for c in symbols]
        for fut in as_completed(futs):
            fut.result()

    primary_src = max(source_votes, key=source_votes.get) if source_votes else ""
    return {
        "ok_count": ok,
        "skipped": skipped,
        "failed_count": len(failed),
        "failed_sample": failed[:12],
        "source_votes": source_votes,
        "primary_source": primary_src,
        "stage_dir": str(stage),
        "csv_files": len(
            [p for p in stage.glob("*.csv") if p.is_file() and not p.name.endswith(".part")]
        ),
    }


def _get_dump_classes() -> tuple[type, type]:
    try:
        from qlib.utils.dumpdata import DumpDataAll, DumpDataUpdate  # type: ignore

        return DumpDataAll, DumpDataUpdate
    except Exception:  # noqa: BLE001
        from server.market.qlib_dump import DumpDataAll, DumpDataUpdate

        return DumpDataAll, DumpDataUpdate


def dump_all(stage: Path, qlib_dir: Path, *, workers: int = 8) -> None:
    DumpDataAll, _ = _get_dump_classes()
    qlib_dir.mkdir(parents=True, exist_ok=True)
    dumper = DumpDataAll(
        data_path=str(stage),
        qlib_dir=str(qlib_dir),
        max_workers=workers,
        include_fields=INCLUDE_FIELDS,
        date_field_name="date",
        symbol_field_name="symbol",
        file_suffix=".csv",
    )
    dumper.dump()


def dump_update(stage: Path, qlib_dir: Path, *, workers: int = 8) -> None:
    _, DumpDataUpdate = _get_dump_classes()
    dumper = DumpDataUpdate(
        data_path=str(stage),
        qlib_dir=str(qlib_dir),
        max_workers=workers,
        include_fields=INCLUDE_FIELDS,
        date_field_name="date",
        symbol_field_name="symbol",
        file_suffix=".csv",
    )
    dumper.dump()


def read_calendar_last(root: Path) -> date | None:
    for rel in ("calendars/day.txt", "calendars/days.txt"):
        path = root / rel
        if not path.is_file():
            continue
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            continue
        try:
            return date.fromisoformat(lines[-1][:10])
        except ValueError:
            continue
    return None


def last_n_trading_days(n: int = 5, *, as_of: date | None = None) -> list[date]:
    """Simplified CN calendar: weekdays only."""
    d = as_of or date.today()
    out: list[date] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def expected_last_trade_day(as_of: date | None = None) -> date:
    d = as_of or date.today()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def swap_new_dir(root: Path, new_dir: Path) -> Path:
    """Atomic-ish replace: root → bak, new → root. Returns backup path."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = root.parent / f"{root.name}.bak.{ts}"
    if root.exists():
        if bak.exists():
            shutil.rmtree(bak)
        root.rename(bak)
    new_dir.rename(root)
    return bak


def validate_dataset(
    root: Path,
    *,
    sample_n: int = 10,
    primary_source: str | None = None,
) -> dict[str, Any]:
    """Calendar continuity + sample close×factor vs live qfq (<0.5%)."""
    errors: list[str] = []
    last = read_calendar_last(root)
    expect = expected_last_trade_day()
    if last is None:
        errors.append("calendars/day.txt 缺失或为空")
    elif last < expect - timedelta(days=10):
        # allow holiday lag up to ~2 weeks of calendar gap check soft
        errors.append(f"日历落后过多: last={last.isoformat()} expect≈{expect.isoformat()}")
    elif last < expect:
        # mild lag (weekend/holiday) — warning only
        pass

    sample_ok = 0
    sample_checked = 0
    sample_detail: list[dict[str, Any]] = []
    inst_path = root / "instruments" / "all.txt"
    codes: list[str] = []
    if inst_path.is_file():
        for ln in inst_path.read_text(encoding="utf-8").splitlines():
            parts = ln.strip().split("\t")
            if parts:
                codes.append(parts[0])
    random.shuffle(codes)
    probe = codes[: max(sample_n, 1)]

    # Prefer qlib D.features if init works
    try:
        import qlib
        from qlib.constant import REG_CN
        from qlib.data import D

        qlib.init(provider_uri=str(root.resolve()), region=REG_CN)
        end_s = (last or expect).isoformat()
        start_s = (last or expect).isoformat()
        for code in probe:
            sample_checked += 1
            try:
                df = D.features([code], ["$close", "$factor"], start_time=start_s, end_time=end_s)
                if df is None or df.empty:
                    errors.append(f"{code}: qlib 空特征")
                    continue
                row = df.iloc[-1]
                close = float(row["$close"])
                factor = float(row["$factor"]) if "$factor" in df.columns else 1.0
                adj = close * factor
                # Compare against live qfq
                from server.market import symbol_sources as ss

                bare = re.sub(r"^(sh|sz|bj)", "", code.lower())
                bars = ss.fetch_kline_tx(bare, start_s.replace("-", ""), end_s.replace("-", ""), "qfq")
                if not bars:
                    bars = ss.fetch_kline_sina(
                        bare, start_s.replace("-", ""), end_s.replace("-", ""), "qfq"
                    )
                live = float(bars[-1]["close"]) if bars else None
                if live is None or live == 0:
                    continue
                err_pct = abs(adj - live) / abs(live) * 100.0
                sample_detail.append(
                    {"symbol": code, "qlib_adj": adj, "live_qfq": live, "err_pct": round(err_pct, 4)}
                )
                if err_pct < 0.5:
                    sample_ok += 1
                else:
                    errors.append(f"{code}: 误差 {err_pct:.3f}% >= 0.5%")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{code}: {type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"qlib 校验初始化失败: {exc}")

    ok = last is not None and (sample_checked == 0 or sample_ok >= max(1, sample_checked // 2))
    if sample_checked and sample_ok == 0:
        ok = False
    result = {
        "ok": ok and not any("日历落后过多" in e or "缺失" in e for e in errors),
        "last_trade_date": last.isoformat() if last else None,
        "expected_trade_date": expect.isoformat(),
        "sample_checked": sample_checked,
        "sample_ok": sample_ok,
        "sample_detail": sample_detail[:10],
        "errors": errors[:20],
        "primary_source": primary_source,
        "source_label": source_display(primary_source),
    }
    return result


def run_full(
    *,
    universe: str = "all",
    start: str = DEFAULT_START,
    end: str | None = None,
    workers: int = 8,
    skip_existing: bool = True,
) -> dict[str, Any]:
    from server.market.no_proxy import disable_system_proxy_process_wide

    # Windows IE proxy (e.g. dead Clash :7897) otherwise ProxyError-floods every EM try.
    disable_system_proxy_process_wide()
    root = qlib_data_root()
    end = end or expected_last_trade_day().isoformat()
    stage = staging_dir(root)
    new_dir = root.parent / f"{root.name}.new"
    symbols = resolve_universe(universe)
    sched_log.info(
        "qlib full build start universe=%s symbols=%d start=%s end=%s stage=%s",
        universe,
        len(symbols),
        start,
        end,
        stage,
    )
    stage_info = stage_universe(
        symbols, start=start, end=end, stage=stage, workers=workers, skip_existing=skip_existing
    )
    if stage_info["csv_files"] < 1:
        return {"ok": False, "message": "staging 无 CSV", "stage": stage_info}

    if new_dir.exists():
        shutil.rmtree(new_dir)
    new_dir.mkdir(parents=True, exist_ok=True)
    dump_all(stage, new_dir, workers=workers)
    primary = stage_info.get("primary_source") or ""
    validation = validate_dataset(new_dir, primary_source=primary)
    if not validation.get("ok"):
        write_meta(
            {
                "mode": "full",
                "ok": False,
                "primary_source": primary,
                "source_label": source_display(primary),
                "validation": validation,
                "last_trade_date": validation.get("last_trade_date"),
            },
            root=new_dir,
        )
        return {
            "ok": False,
            "message": "全量构建校验失败",
            "stage": stage_info,
            "validation": validation,
            "new_dir": str(new_dir),
        }

    bak = None
    if root.exists():
        bak = swap_new_dir(root, new_dir)
    else:
        new_dir.rename(root)

    write_meta(
        {
            "mode": "full",
            "ok": True,
            "primary_source": primary,
            "source_label": source_display(primary),
            "last_trade_date": validation.get("last_trade_date"),
            "universe": universe,
            "validation": validation,
            "backup": str(bak) if bak else None,
        },
        root=root,
    )
    msg = (
        f"全量构建完成，覆盖至 {validation.get('last_trade_date')}，"
        f"来源：{source_display(primary)}"
    )
    sched_log.info("qlib full build ok %s", msg)
    return {
        "ok": True,
        "message": msg,
        "stage": stage_info,
        "validation": validation,
        "qlib_data_dir": str(root),
        "backup": str(bak) if bak else None,
    }


def _update_lock_path(root: Path) -> Path:
    return root.parent / f"{root.name}.update.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _acquire_cross_process_update_lock(root: Path) -> bool:
    global _UPDATE_LOCK_PATH
    path = _update_lock_path(root)
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8").strip()
            pid = int(raw.split()[0]) if raw else 0
        except (OSError, ValueError):
            pid = 0
        if pid and _pid_alive(pid):
            return False
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return False
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
        os.close(fd)
        _UPDATE_LOCK_PATH = path
        return True
    except FileExistsError:
        return False


def _release_cross_process_update_lock() -> None:
    global _UPDATE_LOCK_PATH
    path = _UPDATE_LOCK_PATH
    _UPDATE_LOCK_PATH = None
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def run_update(
    *,
    universe: str = "all",
    lookback_days: int = 5,
    workers: int = 8,
) -> dict[str, Any]:
    from server.market.no_proxy import disable_system_proxy_process_wide

    if not _UPDATE_LOCK.acquire(blocking=False):
        return {"ok": False, "skipped": True, "message": "qlib 增量更新已在进行中（本进程），跳过本次"}

    root = qlib_data_root()
    if not _acquire_cross_process_update_lock(root):
        _UPDATE_LOCK.release()
        return {"ok": False, "skipped": True, "message": "qlib 增量更新已在进行中（其他进程），跳过本次"}

    try:
        return _run_update_impl(
            universe=universe,
            lookback_days=lookback_days,
            workers=workers,
            disable_proxy=disable_system_proxy_process_wide,
        )
    finally:
        _release_cross_process_update_lock()
        _UPDATE_LOCK.release()


def _run_update_impl(
    *,
    universe: str,
    lookback_days: int,
    workers: int,
    disable_proxy: Callable[[], None],
) -> dict[str, Any]:
    disable_proxy()
    root = qlib_data_root()
    if not root.exists() or not (root / "calendars" / "day.txt").is_file():
        return {
            "ok": False,
            "skipped": False,
            "message": "QLIB 数据目录不完整，请先执行 --full",
        }

    days = last_n_trading_days(lookback_days)
    start = days[0].isoformat()
    end = days[-1].isoformat()
    # Incremental staging (separate folder; DumpDataUpdate merges by date)
    stage = root.parent / f"{root.name}.csv_update"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    symbols = resolve_universe(universe)
    # Prefer instruments all.txt so IPOs from universe are added; keep delisted in instruments
    inst = root / "instruments" / "all.txt"
    if inst.is_file():
        for ln in inst.read_text(encoding="utf-8").splitlines():
            parts = ln.strip().split("\t")
            if not parts:
                continue
            bare = re.sub(r"^(sh|sz|bj)", "", parts[0].lower())
            if bare.isdigit():
                symbols.append(bare)
        symbols = sorted(set(symbols))

    sched_log.info(
        "qlib update start symbols=%d window=%s→%s",
        len(symbols),
        start,
        end,
    )
    stage_info = stage_universe(
        symbols, start=start, end=end, stage=stage, workers=workers, skip_existing=False
    )
    if stage_info["csv_files"] < 1:
        return {"ok": False, "message": "增量 staging 无数据", "stage": stage_info}

    before_last = read_calendar_last(root)
    dump_update(stage, root, workers=workers)
    primary = stage_info.get("primary_source") or ""
    validation = validate_dataset(root, primary_source=primary)
    after_last = read_calendar_last(root)

    # Idempotency: calendar must not shrink; duplicate run should keep same last
    if before_last and after_last and after_last < before_last:
        validation["ok"] = False
        validation.setdefault("errors", []).append("日历回退（非幂等）")

    write_meta(
        {
            "mode": "update",
            "ok": bool(validation.get("ok")),
            "primary_source": primary,
            "source_label": source_display(primary),
            "last_trade_date": after_last.isoformat() if after_last else None,
            "validation": validation,
            "window": {"start": start, "end": end},
        },
        root=root,
    )
    ok = bool(validation.get("ok"))
    msg = (
        f"增量更新{'成功' if ok else '失败'}，覆盖至 {after_last}，"
        f"来源：{source_display(primary)}"
    )
    sched_log.info("qlib update %s", msg)
    return {
        "ok": ok,
        "message": msg,
        "stage": stage_info,
        "validation": validation,
        "last_trade_date": after_last.isoformat() if after_last else None,
        "qlib_data_dir": str(root),
    }


def query_kline_from_qlib(
    symbol: str,
    *,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Return OHLCV bars from local qlib ($close is raw; chart uses close×factor)."""
    root = qlib_data_root()
    if not root.exists():
        raise RuntimeError("QLIB_DATA_DIR 不存在")
    import qlib
    from qlib.constant import REG_CN
    from qlib.data import D

    qlib.init(provider_uri=str(root.resolve()), region=REG_CN)
    code = to_qlib_symbol(symbol).upper()
    end_d = date.fromisoformat(end) if end else (read_calendar_last(root) or date.today())
    start_d = date.fromisoformat(start) if start else end_d - timedelta(days=180)
    df = D.features(
        [code],
        ["$open", "$high", "$low", "$close", "$volume", "$amount", "$vwap", "$factor"],
        start_time=start_d.isoformat(),
        end_time=end_d.isoformat(),
    )
    if df is None or df.empty:
        raise RuntimeError(f"qlib 无 K 线: {code}")
    # Flatten MultiIndex if present
    if isinstance(df.index, pd.MultiIndex):
        df = df.reset_index()
        date_col = "datetime" if "datetime" in df.columns else df.columns[0]
    else:
        df = df.copy()
        df = df.reset_index()
        date_col = df.columns[0]

    bars: list[dict[str, Any]] = []
    for _, r in df.iterrows():
        dt = str(r[date_col])[:10]
        factor = float(r.get("$factor") or 1.0)
        if factor != factor or abs(factor) < 1e-12:
            factor = 1.0
        close = float(r["$close"]) * factor
        open_p = float(r["$open"]) * factor if r.get("$open") == r.get("$open") else close
        high = float(r["$high"]) * factor if r.get("$high") == r.get("$high") else close
        low = float(r["$low"]) * factor if r.get("$low") == r.get("$low") else close
        bars.append(
            {
                "date": dt,
                "open": round(open_p, 4),
                "high": round(high, 4),
                "low": round(low, 4),
                "close": round(close, 4),
                "volume": float(r.get("$volume") or 0),
            }
        )
    meta = read_meta(root)
    return {
        "bars": bars,
        "source": "plugin.qlib_bridge.local",
        "data_asof": bars[-1]["date"] if bars else None,
        "provider_source": meta.get("primary_source"),
        "source_label": meta.get("source_label") or source_display(meta.get("primary_source")),
    }
