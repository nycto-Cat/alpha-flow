"""Market data error taxonomy — empty window ≠ source failure."""

from __future__ import annotations

from typing import Any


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
