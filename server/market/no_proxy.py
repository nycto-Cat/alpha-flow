"""Disable dead Windows/IE system proxies for domestic market HTTP.

Python ``urllib.request.getproxies()`` (and thus ``requests`` / akshare) honor
Internet Options even when ``HTTP_PROXY`` env is empty. A stopped local Clash
on ``127.0.0.1:7897`` then turns every 东财 call into ``ProxyError``.

``requests.utils`` binds ``getproxies`` at import time — patching only
``urllib.request.getproxies`` is not enough; we patch both (ref-counted).
"""

from __future__ import annotations

import os
import threading
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

_lock = threading.RLock()
_depth = 0
_saved_env: dict[str, str] | None = None
_prev: dict[str, Any] = {}


def _empty_proxies() -> dict[str, Any]:
    return {}


def _targets() -> list[tuple[Any, str]]:
    """Modules that may hold a bound getproxies reference."""
    out: list[tuple[Any, str]] = [(urllib.request, "getproxies")]
    if hasattr(urllib.request, "getproxies_environment"):
        out.append((urllib.request, "getproxies_environment"))
    try:
        import requests.utils as req_utils

        out.append((req_utils, "getproxies"))
    except Exception:  # noqa: BLE001
        pass
    try:
        import urllib3.util as u3

        if hasattr(u3, "getproxies"):
            out.append((u3, "getproxies"))
    except Exception:  # noqa: BLE001
        pass
    return out


def _apply() -> None:
    global _saved_env
    _saved_env = {}
    for key in _PROXY_ENV_KEYS:
        if key in os.environ:
            _saved_env[key] = os.environ.pop(key)
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"
    _prev.clear()
    for mod, attr in _targets():
        key = f"{getattr(mod, '__name__', id(mod))}.{attr}"
        _prev[key] = (mod, attr, getattr(mod, attr, None))
        setattr(mod, attr, _empty_proxies)


def _restore() -> None:
    global _saved_env
    for _key, (mod, attr, fn) in list(_prev.items()):
        if fn is not None:
            setattr(mod, attr, fn)
    _prev.clear()
    for key in ("NO_PROXY", "no_proxy"):
        if os.environ.get(key) == "*":
            os.environ.pop(key, None)
    if _saved_env:
        for key, val in _saved_env.items():
            os.environ[key] = val
    _saved_env = None


@contextmanager
def without_system_proxy() -> Iterator[None]:
    """Ignore env + OS proxy tables while the context (any thread) is active."""
    global _depth
    with _lock:
        if _depth == 0:
            _apply()
        _depth += 1
    try:
        yield
    finally:
        with _lock:
            _depth -= 1
            if _depth == 0:
                _restore()


def disable_system_proxy_process_wide() -> None:
    """Leave proxies off for the rest of the process (qlib full/update builds)."""
    global _depth
    with _lock:
        if _depth == 0:
            _apply()
        _depth = max(_depth, 1)
