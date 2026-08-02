"""Market data error taxonomy — empty window ≠ source failure."""

from __future__ import annotations

from typing import Any

_CONN_EXCEPTION_TYPES = (ConnectionError, TimeoutError, OSError)
_CONN_MSG_MARKERS = (
    "ConnectionError",
    "TimeoutError",
    "RemoteDisconnected",
    "Connection aborted",
    "Connection reset",
    "Max retries exceeded",
    "HTTPSConnectionPool",
    "ConnectTimeout",
    "Read timed out",
    "ProxyError",
    "Connection refused",
    "Name or service not known",
    "timed out after",
)


def is_connection_class_failure(exc: BaseException | None = None, *, msg: str | None = None) -> bool:
    """True for network/timeout outages (not per-symbol no-data)."""
    if isinstance(exc, NoDataEverywhere):
        return False
    if exc is not None:
        if isinstance(exc, _CONN_EXCEPTION_TYPES):
            return True
        text = str(exc)
    else:
        text = msg or ""
    if "窗口内无交易数据" in text:
        return False
    if "全部数据源失败" in text:
        return any(m in text for m in _CONN_MSG_MARKERS)
    return any(m in text for m in _CONN_MSG_MARKERS)


class NoDataError(Exception):
    """A single source returned empty bars for this symbol/window (not a source outage)."""

    def __init__(
        self,
        message: str = "no data",
        *,
        symbol: str = "",
        window: str = "",
        source: str = "",
    ) -> None:
        self.symbol = symbol or ""
        self.window = window or ""
        self.source = source or ""
        parts = [message]
        if self.symbol or self.window:
            parts.append(f"symbol={self.symbol or '?'} window={self.window or '?'}")
        if self.source:
            parts.append(f"source={self.source}")
        super().__init__(" ".join(parts))


class NoDataEverywhere(Exception):
    """Every source in the failover chain returned no data (not「全部数据源失败」)."""

    def __init__(
        self,
        key: str,
        *,
        symbol: str = "",
        window: str = "",
        no_data_sources: list[str] | None = None,
    ) -> None:
        self.key = key
        self.symbol = symbol or ""
        self.window = window or ""
        self.no_data_sources = list(no_data_sources or [])
        detail = "、".join(self.no_data_sources) or "all"
        super().__init__(
            f"{key} 窗口内无交易数据（源均空：{detail}）"
            + (f" symbol={self.symbol}" if self.symbol else "")
            + (f" window={self.window}" if self.window else "")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "no_data_everywhere",
            "key": self.key,
            "symbol": self.symbol,
            "window": self.window,
            "no_data_sources": self.no_data_sources,
        }
