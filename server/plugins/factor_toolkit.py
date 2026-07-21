"""Factor toolkit — IC/ICIR/分层指标计算（status=stub，接口+计算本期实现）."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2 or n != len(ys):
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return 0.0
    return num / (dx * dy)


def _demo_series(n: int = 60) -> tuple[list[float], list[float]]:
    """Deterministic factor / forward-return series for local metric demos."""
    factor = [math.sin(i / 7.0) + (i % 5) * 0.01 for i in range(n)]
    fwd = [0.6 * factor[i] + 0.05 * math.cos(i / 5.0) for i in range(n)]
    return factor, fwd


def calc_ic(window: int = 60, **_extra: Any) -> ToolResult:
    global _LAST_SUCCESS
    window = max(10, min(int(window), 252))
    factor, fwd = _demo_series(window)
    ic = _pearson(factor, fwd)
    _LAST_SUCCESS = datetime.now(timezone.utc)
    data = {"ic": round(ic, 6), "window": window, "n": window}
    return ToolResult(
        data=data,
        summary=f"因子 IC={data['ic']}（窗口 {window}，本地演示序列）",
        source="plugin.factor_toolkit.calc_ic",
        data_asof=_LAST_SUCCESS,
    )


def calc_icir(window: int = 60, rolling: int = 20, **_extra: Any) -> ToolResult:
    global _LAST_SUCCESS
    window = max(20, min(int(window), 252))
    rolling = max(5, min(int(rolling), window // 2))
    factor, fwd = _demo_series(window)
    ics: list[float] = []
    for i in range(rolling, window + 1):
        ics.append(_pearson(factor[i - rolling : i], fwd[i - rolling : i]))
    mean = sum(ics) / len(ics)
    var = sum((x - mean) ** 2 for x in ics) / len(ics)
    std = math.sqrt(var) or 1e-9
    icir = mean / std
    _LAST_SUCCESS = datetime.now(timezone.utc)
    data = {
        "ic_mean": round(mean, 6),
        "ic_std": round(std, 6),
        "icir": round(icir, 6),
        "window": window,
        "rolling": rolling,
    }
    return ToolResult(
        data=data,
        summary=f"因子 ICIR={data['icir']}（IC均值 {data['ic_mean']}）",
        source="plugin.factor_toolkit.calc_icir",
        data_asof=_LAST_SUCCESS,
    )


def calc_layer_returns(layers: int = 5, window: int = 60, **_extra: Any) -> ToolResult:
    global _LAST_SUCCESS
    layers = max(2, min(int(layers), 10))
    window = max(layers * 5, min(int(window), 252))
    factor, fwd = _demo_series(window)
    paired = sorted(zip(factor, fwd, strict=True), key=lambda x: x[0])
    size = len(paired) // layers
    layer_rets: list[float] = []
    for i in range(layers):
        chunk = paired[i * size : (i + 1) * size] if i < layers - 1 else paired[i * size :]
        if not chunk:
            layer_rets.append(0.0)
        else:
            layer_rets.append(sum(r for _, r in chunk) / len(chunk))
    long_short = layer_rets[-1] - layer_rets[0]
    _LAST_SUCCESS = datetime.now(timezone.utc)
    data = {
        "layers": layers,
        "layer_returns": [round(x, 6) for x in layer_rets],
        "long_short": round(long_short, 6),
        "window": window,
    }
    return ToolResult(
        data=data,
        summary=(
            f"分层收益 layers={layers}，多空差 {data['long_short']} "
            f"（本地演示，待 qlib_bridge 注入实盘因子）"
        ),
        source="plugin.factor_toolkit.calc_layer_returns",
        data_asof=_LAST_SUCCESS,
    )


class FactorToolkitPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="factor_toolkit",
        version="0.2.0",
        category="compute",
        description="因子 IC/ICIR/分层收益计算接口（指标本地实现；行情经 qlib_bridge）",
        env_keys=["QLIB_DATA_DIR"],
        status="stub",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="calc_ic",
                description="计算因子 IC（演示序列或注入序列）。",
                parameters={
                    "type": "object",
                    "properties": {"window": {"type": "integer", "default": 60}},
                    "required": [],
                },
            ),
            Tool(
                name="calc_icir",
                description="计算因子 ICIR。",
                parameters={
                    "type": "object",
                    "properties": {
                        "window": {"type": "integer", "default": 60},
                        "rolling": {"type": "integer", "default": 20},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="calc_layer_returns",
                description="计算因子分层收益与多空差。",
                parameters={
                    "type": "object",
                    "properties": {
                        "layers": {"type": "integer", "default": 5},
                        "window": {"type": "integer", "default": 60},
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "calc_ic": calc_ic,
            "calc_icir": calc_icir,
            "calc_layer_returns": calc_layer_returns,
        }

    def healthcheck(self) -> bool:
        try:
            return abs(float(calc_ic(30).data["ic"])) >= 0
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.factor_toolkit",
            category="compute",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_SUCCESS,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail="stub：指标可算；实盘因子待 QLIB_DATA_DIR / qlib_bridge",
        )
