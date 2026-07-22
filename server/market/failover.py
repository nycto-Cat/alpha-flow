"""Generic multi-source failover — per-key timeout, fail counts, 30min probe."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any, Callable, Generic, TypeVar

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

T = TypeVar("T")

DEFAULT_FAIL_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 30 * 60


@dataclass
class SourceSpec(Generic[T]):
    """One attempt in a failover chain."""

    id: str
    source_tag: str
    timeout_s: float
    run: Callable[[], T]


@dataclass
class _KeyState:
    fail_count: int = 0
    skip_until_mono: float = 0.0
    last_error: str = ""
    last_source: str = ""


_STATE: dict[str, _KeyState] = {}


def _state(key: str) -> _KeyState:
    st = _STATE.get(key)
    if st is None:
        st = _KeyState()
        _STATE[key] = st
    return st


def failover_status(key: str) -> dict[str, Any]:
    st = _state(key)
    now = time.monotonic()
    left = max(0.0, st.skip_until_mono - now)
    return {
        "key": key,
        "fail_count": st.fail_count,
        "cooldown_remaining_s": round(left, 1),
        "skipped": left > 0,
        "last_error": st.last_error,
        "last_source": st.last_source,
    }


def _run_timed(fn: Callable[[], T], timeout_s: float, *, label: str) -> T:
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout_s)
        except FuturesTimeout as exc:
            raise TimeoutError(f"{label} timed out after {timeout_s:.0f}s") from exc


def run_chain(
    key: str,
    sources: list[SourceSpec[T]],
    *,
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    cooldown_s: float = DEFAULT_COOLDOWN_S,
) -> tuple[T, str]:
    """
    Try sources in order. Primary (index 0) uses fail-count + cooldown skip.
    Returns (result, source_tag). Raises RuntimeError listing all failures.
    """
    if not sources:
        raise RuntimeError(f"failover {key}: empty source list")

    st = _state(key)
    now = time.monotonic()
    primary = sources[0]
    skip_primary = now < st.skip_until_mono
    was_degraded = skip_primary or st.fail_count > 0 or (
        st.last_source and st.last_source != primary.source_tag
    )
    errors: dict[str, str] = {}

    ordered = sources[1:] + ([] if skip_primary else [])
    if skip_primary:
        logger.info(
            "failover %s: primary %s in cooldown (%.0fs) — try backups first",
            key,
            primary.id,
            st.skip_until_mono - now,
        )
        attempt_list = list(sources[1:])
        # After backups, optional last-ditch primary if all backups fail — handled below
    else:
        attempt_list = list(sources)

    def _try(spec: SourceSpec[T]) -> T | None:
        try:
            val = _run_timed(spec.run, spec.timeout_s, label=spec.source_tag)
            if spec.id == primary.id:
                recovered = was_degraded or st.fail_count > 0
                st.fail_count = 0
                st.skip_until_mono = 0.0
                st.last_error = ""
                if recovered:
                    msg = f"已恢复首选源 {spec.source_tag} ({key})"
                    logger.info("%s", msg)
                    sched_log.info("%s", msg)
            st.last_source = spec.source_tag
            logger.info("failover %s ok via %s", key, spec.source_tag)
            return val
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            errors[spec.source_tag] = msg[:280]
            st.last_error = msg[:280]
            logger.warning("failover %s %s failed: %s", key, spec.source_tag, msg)
            if spec.id == primary.id:
                st.fail_count += 1
                if st.fail_count >= fail_threshold:
                    st.skip_until_mono = time.monotonic() + cooldown_s
                    logger.warning(
                        "failover %s: primary failed %d× — skip %.0fs",
                        key,
                        st.fail_count,
                        cooldown_s,
                    )
            return None

    for spec in attempt_list:
        val = _try(spec)
        if val is not None:
            return val, spec.source_tag

    # Cooldown path: backups failed → probe primary once
    if skip_primary:
        val = _try(primary)
        if val is not None:
            return val, primary.source_tag

    detail = "；".join(f"{k}: {v}" for k, v in errors.items()) or "unknown"
    raise RuntimeError(f"{key} 全部数据源失败：{detail}")
