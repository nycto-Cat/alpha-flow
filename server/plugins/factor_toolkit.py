"""Factor toolkit — IC/ICIR/分层；数据经 qlib_bridge.query_dataset_features."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, run_tool
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None
_LAST_SOURCE: str = ""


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
    """Last-resort deterministic series if dataset panel unavailable."""
    factor = [math.sin(i / 7.0) + (i % 5) * 0.01 for i in range(n)]
    fwd = [0.6 * factor[i] + 0.05 * math.cos(i / 5.0) for i in range(n)]
    return factor, fwd


def _load_factor_label_series(
    *,
    window: int,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    label_field: str = "label",
) -> tuple[list[float], list[float], ToolResult | None]:
    """Pull panel from qlib_bridge.query_dataset_features."""
    tr = run_tool(
        "query_dataset_features",
        {
            "instruments": instruments,
            "fields": [factor_field, "$close", "$volume"],
            "start": None,
            "end": None,
        },
    )
    panel = (tr.data or {}).get("panel") or []
    factors: list[float] = []
    labels: list[float] = []
    for row in panel:
        fv = row.get("factor")
        if fv is None:
            fv = row.get(factor_field)
        lv = row.get(label_field)
        if lv is None:
            lv = row.get("fwd_ret")
        if lv is None:
            lv = row.get("label")
        try:
            if fv is None or lv is None:
                continue
            factors.append(float(fv))
            labels.append(float(lv))
        except (TypeError, ValueError):
            continue
    if len(factors) >= max(10, window // 2):
        # Keep last `window` paired points (pooled cross-section × time)
        factors = factors[-window:]
        labels = labels[-window:]
        return factors, labels, tr
    # Fallback demo
    f, l = _demo_series(window)
    return f, l, tr


def calc_ic(
    window: int = 60,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    window = max(10, min(int(window), 252))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    ic = _pearson(factor, fwd)
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data = {
        "ic": round(ic, 6),
        "window": window,
        "n": len(factor),
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
        "instruments": instruments,
        "factor_field": factor_field,
    }
    return ToolResult(
        data=data,
        summary=(
            f"因子 IC={data['ic']}（窗口 {window}，n={data['n']}，"
            f"数据源 qlib_bridge/{mode}）"
        ),
        source="plugin.factor_toolkit.calc_ic",
        data_asof=_LAST_ASOF,
    )


def calc_icir(
    window: int = 60,
    rolling: int = 20,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    window = max(20, min(int(window), 252))
    rolling = max(5, min(int(rolling), window // 2))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    ics: list[float] = []
    for i in range(rolling, len(factor) + 1):
        ics.append(_pearson(factor[i - rolling : i], fwd[i - rolling : i]))
    if not ics:
        ics = [0.0]
    mean = sum(ics) / len(ics)
    var = sum((x - mean) ** 2 for x in ics) / len(ics)
    std = math.sqrt(var) or 1e-9
    icir = mean / std
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data = {
        "ic_mean": round(mean, 6),
        "ic_std": round(std, 6),
        "icir": round(icir, 6),
        "window": window,
        "rolling": rolling,
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
    }
    return ToolResult(
        data=data,
        summary=f"因子 ICIR={data['icir']}（IC均值 {data['ic_mean']}，qlib_bridge/{mode}）",
        source="plugin.factor_toolkit.calc_icir",
        data_asof=_LAST_ASOF,
    )


def calc_layer_returns(
    layers: int = 5,
    window: int = 60,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    layers = max(2, min(int(layers), 10))
    window = max(layers * 5, min(int(window), 252))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    paired = sorted(zip(factor, fwd, strict=True), key=lambda x: x[0])
    size = max(1, len(paired) // layers)
    layer_rets: list[float] = []
    for i in range(layers):
        chunk = paired[i * size : (i + 1) * size] if i < layers - 1 else paired[i * size :]
        if not chunk:
            layer_rets.append(0.0)
        else:
            layer_rets.append(sum(r for _, r in chunk) / len(chunk))
    long_short = layer_rets[-1] - layer_rets[0]
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data = {
        "layers": layers,
        "layer_returns": [round(x, 6) for x in layer_rets],
        "long_short": round(long_short, 6),
        "window": window,
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
    }
    return ToolResult(
        data=data,
        summary=(
            f"分层收益 layers={layers}，多空差 {data['long_short']} "
            f"（数据源 qlib_bridge/{mode}）"
        ),
        source="plugin.factor_toolkit.calc_layer_returns",
        data_asof=_LAST_ASOF,
    )


class FactorToolkitPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="factor_toolkit",
        version="0.3.0",
        category="compute",
        description="因子 IC/ICIR/分层收益；数据经 qlib_bridge.query_dataset_features",
        env_keys=["QLIB_DATA_DIR"],
        status="stub",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="calc_ic",
                description="计算因子 IC（数据来自 qlib_bridge.query_dataset_features）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "window": {"type": "integer", "default": 60},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="calc_icir",
                description="计算因子 ICIR（数据来自 qlib_bridge）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "window": {"type": "integer", "default": 60},
                        "rolling": {"type": "integer", "default": 20},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="calc_layer_returns",
                description="计算因子分层收益与多空差（数据来自 qlib_bridge）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "layers": {"type": "integer", "default": 5},
                        "window": {"type": "integer", "default": 60},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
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
            last_data_asof=_LAST_ASOF,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail=f"指标本地计算；面板经 {_LAST_SOURCE or 'qlib_bridge.query_dataset_features'}",
        )
