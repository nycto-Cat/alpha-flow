"""Generic multi-source failover — per-source timeout, fail counts, 30min probe."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, TypeVar

from server.market.errors import NoDataError, NoDataEverywhere

logger = logging.getLogger(__name__)
sched_log = logging.getLogger("alphaflow.scheduler")

T = TypeVar("T")

DEFAULT_FAIL_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 30 * 60
PRIMARY_PROBE_COOLDOWN_STEPS = (60.0, 300.0, 900.0)  # 1m → 5m → 15m


def _is_infra_proxy_fail(msg: str) -> bool:
    """Dead local Clash / system proxy — trip source cooldown immediately."""
    low = (msg or "").lower()
    return any(
        x in low
        for x in (
            "proxyerror",
            "unable to connect to proxy",
            "cannot connect to proxy",
            "proxy connection",
        )
    )


@dataclass
class SourceSpec(Generic[T]):
    """One attempt in a failover chain."""

    id: str
    source_tag: str
    timeout_s: float
    run: Callable[[], T]


@dataclass
class _SourceCoolState:
    fail_count: int = 0
    skip_until_mono: float = 0.0
    last_error: str = ""


@dataclass
class _KeyState:
    fail_count: int = 0  # primary alias (compat)
    skip_until_mono: float = 0.0  # primary alias (compat)
    last_error: str = ""
    last_source: str = ""
    by_id: dict[str, _SourceCoolState] = field(default_factory=dict)


_STATE: dict[str, _KeyState] = {}


def reset_failover_state(key: str | None = None) -> None:
    """Test helper — clear cooldown / fail counters."""
    if key is None:
        _STATE.clear()
    else:
        _STATE.pop(key, None)


def _state(key: str) -> _KeyState:
    st = _STATE.get(key)
    if st is None:
        st = _KeyState()
        _STATE[key] = st
    return st


def _src(st: _KeyState, source_id: str) -> _SourceCoolState:
    s = st.by_id.get(source_id)
    if s is None:
        s = _SourceCoolState()
        st.by_id[source_id] = s
    return s


def failover_status(key: str) -> dict[str, Any]:
    st = _state(key)
    now = time.monotonic()
    left = max(0.0, st.skip_until_mono - now)
    per: dict[str, Any] = {}
    for sid, ss in st.by_id.items():
        per[sid] = {
            "fail_count": ss.fail_count,
            "cooldown_remaining_s": round(max(0.0, ss.skip_until_mono - now), 1),
            "skipped": now < ss.skip_until_mono,
            "last_error": ss.last_error,
        }
    return {
        "key": key,
        "fail_count": st.fail_count,
        "cooldown_remaining_s": round(left, 1),
        "skipped": left > 0,
        "last_error": st.last_error,
        "last_source": st.last_source,
        "sources": per,
    }


def _run_timed(fn: Callable[[], T], timeout_s: float, *, label: str) -> T:
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=timeout_s)
        except FuturesTimeout as exc:
            # Py3.10+: concurrent.futures.TimeoutError is builtin TimeoutError.
            # If the worker already finished with TimeoutError, re-raise that — not a timed-out wait.
            if fut.done():
                worker_exc = fut.exception()
                if worker_exc is not None:
                    raise worker_exc
            raise TimeoutError(f"{label} timed out after {timeout_s:.0f}s") from exc


def _probe_cooldown_s(fail_count: int) -> float:
    idx = min(max(int(fail_count) - 1, 0), len(PRIMARY_PROBE_COOLDOWN_STEPS) - 1)
    return PRIMARY_PROBE_COOLDOWN_STEPS[idx]


def _cooldown_minutes_remaining(skip_until_mono: float, *, now: float) -> int:
    rem = max(0.0, skip_until_mono - now)
    return max(1, int((rem + 59) // 60))


def _format_chain_failure_detail(
    sources: list[SourceSpec[Any]],
    *,
    errors: dict[str, str],
    st: _KeyState,
    now: float,
    per_source_cooldown: bool,
    primary: SourceSpec[Any],
) -> str:
    parts: list[str] = []

    def _cooling(spec: SourceSpec[Any]) -> bool:
        if per_source_cooldown:
            return now < _src(st, spec.id).skip_until_mono
        return spec.id == primary.id and now < st.skip_until_mono

    for spec in sources:
        tag = spec.source_tag
        if tag in errors:
            parts.append(f"{tag}: {errors[tag]}")
        elif _cooling(spec):
            if per_source_cooldown:
                rem_mono = _src(st, spec.id).skip_until_mono
            else:
                rem_mono = st.skip_until_mono
            mins = _cooldown_minutes_remaining(rem_mono, now=now)
            parts.append(f"{tag}(熔断中, 剩余~{mins}m)")
    return "；".join(parts)


def run_chain(
    key: str,
    sources: list[SourceSpec[T]],
    *,
    fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
    cooldown_s: float = DEFAULT_COOLDOWN_S,
    per_source_cooldown: bool = False,
    primary_probe_shared_key: str | None = None,
    symbol: str = "",
    window: str = "",
) -> tuple[T, str]:
    """
    Try sources in order.

    Default: primary (index 0) uses fail-count + cooldown skip.
    ``per_source_cooldown=True``: every source has independent fail count / 30min probe.
    Returns (result, source_tag).

    Empty windows raise ``NoDataEverywhere`` (not a source-health failure).
    True exceptions among sources raise RuntimeError listing only those failures.
    """
    if not sources:
        raise RuntimeError(f"failover {key}: empty source list")

    st = _state(key)
    now = time.monotonic()
    primary = sources[0]
    errors: dict[str, str] = {}
    no_data_tags: list[str] = []

    def _cooling(spec: SourceSpec[T]) -> bool:
        if per_source_cooldown:
            return now < _src(st, spec.id).skip_until_mono
        return spec.id == primary.id and now < st.skip_until_mono

    skip_primary = _cooling(primary)
    was_degraded = skip_primary or st.fail_count > 0 or (
        st.last_source and st.last_source != primary.source_tag
    )

    if per_source_cooldown:
        active = [s for s in sources if not _cooling(s)]
        attempt_list = active if active else list(sources)
        if skip_primary and active:
            logger.info(
                "failover %s: primary %s in cooldown — try %s first",
                key,
                primary.id,
                [s.id for s in attempt_list],
            )
    elif skip_primary:
        logger.info(
            "failover %s: primary %s in cooldown (%.0fs) — try backups first",
            key,
            primary.id,
            st.skip_until_mono - now,
        )
        attempt_list = list(sources[1:])
    else:
        attempt_list = list(sources)

    def _note_fail(spec: SourceSpec[T], msg: str) -> None:
        errors[spec.source_tag] = msg[:280]
        st.last_error = msg[:280]
        infra = _is_infra_proxy_fail(msg)
        if per_source_cooldown:
            ss = _src(st, spec.id)
            ss.fail_count += fail_threshold if infra else 1
            ss.last_error = msg[:280]
            if ss.fail_count >= fail_threshold:
                ss.skip_until_mono = time.monotonic() + cooldown_s
                logger.warning(
                    "failover %s: %s failed %d×%s — skip %.0fs",
                    key,
                    spec.source_tag,
                    ss.fail_count,
                    " (proxy/infra)" if infra else "",
                    cooldown_s,
                )
            if spec.id == primary.id:
                st.fail_count = ss.fail_count
                st.skip_until_mono = ss.skip_until_mono
            return
        if spec.id == primary.id:
            st.fail_count += fail_threshold if infra else 1
            if st.fail_count >= fail_threshold:
                st.skip_until_mono = time.monotonic() + cooldown_s
                logger.warning(
                    "failover %s: primary failed %d×%s — skip %.0fs",
                    key,
                    st.fail_count,
                    " (proxy/infra)" if infra else "",
                    cooldown_s,
                )

    def _note_ok(spec: SourceSpec[T]) -> None:
        if per_source_cooldown:
            ss = _src(st, spec.id)
            recovered = (
                (spec.id == primary.id and was_degraded)
                or ss.fail_count > 0
                or ss.skip_until_mono > 0
            )
            ss.fail_count = 0
            ss.skip_until_mono = 0.0
            ss.last_error = ""
            if spec.id == primary.id:
                st.fail_count = 0
                st.skip_until_mono = 0.0
                st.last_error = ""
                if recovered:
                    msg = f"已恢复首选源 {spec.source_tag} ({key})"
                    logger.info("%s", msg)
                    sched_log.info("%s", msg)
        elif spec.id == primary.id:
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

    def _note_no_data(spec: SourceSpec[T], exc: NoDataError) -> None:
        # Count as no_data only — do not pollute source health / fail_count
        tag = spec.source_tag
        if tag not in no_data_tags:
            no_data_tags.append(tag)
        logger.debug(
            "failover %s %s no_data: %s",
            key,
            tag,
            exc,
        )

    def _try(spec: SourceSpec[T]) -> T | None:
        try:
            val = _run_timed(spec.run, spec.timeout_s, label=spec.source_tag)
            _note_ok(spec)
            return val
        except NoDataError as exc:
            _note_no_data(spec, exc)
            return None
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {exc}"
            logger.warning("failover %s %s failed: %s", key, spec.source_tag, msg)
            _note_fail(spec, msg)
            return None

    for spec in attempt_list:
        val = _try(spec)
        if val is not None:
            return val, spec.source_tag

    # Cooldown path: backups failed → probe primary once (if not already tried)
    if skip_primary and primary not in attempt_list:
        probe_blocked = False
        if primary_probe_shared_key:
            pst = _state(primary_probe_shared_key)
            pss = _src(pst, primary.id)
            if now < pss.skip_until_mono:
                probe_blocked = True
        if not probe_blocked:
            val = _try(primary)
            if val is not None:
                if primary_probe_shared_key:
                    pst = _state(primary_probe_shared_key)
                    pss = _src(pst, primary.id)
                    pss.fail_count = 0
                    pss.skip_until_mono = 0.0
                    pss.last_error = ""
                return val, primary.source_tag
            if primary_probe_shared_key and primary.source_tag in errors:
                pst = _state(primary_probe_shared_key)
                pss = _src(pst, primary.id)
                pss.fail_count += 1
                cd = _probe_cooldown_s(pss.fail_count)
                pss.skip_until_mono = time.monotonic() + cd
                pss.last_error = errors.get(primary.source_tag, pss.last_error)
                logger.warning(
                    "failover %s: shared primary probe failed %d× — throttle %.0fs",
                    primary_probe_shared_key,
                    pss.fail_count,
                    cd,
                )

    # All exhausted
    if errors or any(
        (per_source_cooldown and now < _src(st, s.id).skip_until_mono)
        or (not per_source_cooldown and s.id == primary.id and now < st.skip_until_mono)
        for s in sources
    ):
        detail = _format_chain_failure_detail(
            sources,
            errors=errors,
            st=st,
            now=now,
            per_source_cooldown=per_source_cooldown,
            primary=primary,
        )
        if detail:
            raise RuntimeError(f"{key} 全部数据源失败：{detail}")

    if no_data_tags:
        raise NoDataEverywhere(
            key,
            symbol=symbol,
            window=window,
            no_data_sources=no_data_tags,
        )

    raise RuntimeError(f"{key} 全部数据源失败：unknown")
