"""Local technical indicators — MACD / KDJ / Bollinger / MA (active)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, require_symbol, run_tool
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None


def _touch(asof: datetime) -> None:
    global _LAST_SUCCESS, _LAST_ASOF
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = asof


def _closes(symbol: str) -> tuple[list[float], ToolResult]:
    """Prefer real kline via registry (akshare); fall back gracefully."""
    kline = run_tool("query_kline", {"symbol": symbol})
    bars = (kline.data or {}).get("bars") or []
    if bars:
        closes = [float(b["close"]) for b in bars if b.get("close") is not None]
        return closes, kline
    # Legacy demo quote path (bars embedded) if kline unavailable
    quote = run_tool("query_quote", {"symbol": symbol})
    bars = (quote.data or {}).get("bars") or []
    closes = [float(b["close"]) for b in bars if isinstance(b, dict) and b.get("close") is not None]
    return closes, quote


def _ema(series: list[float], span: int) -> list[float]:
    if not series:
        return []
    alpha = 2 / (span + 1)
    out = [series[0]]
    for x in series[1:]:
        out.append(alpha * x + (1 - alpha) * out[-1])
    return out


def calc_ma(symbol: str | None = None, window: int = 20, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_ma")
    if err is not None:
        return err
    symbol = code
    window = max(2, min(int(window), 120))
    closes, quote = _closes(symbol)
    if len(closes) < window:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 MA{window}",
            source="plugin.tech_indicators.calc_ma",
            data_asof=quote.data_asof,
        )
    ma = sum(closes[-window:]) / window
    _touch(quote.data_asof)
    data = {
        "symbol": symbol,
        "window": window,
        "ma": round(ma, 4),
        "last": round(closes[-1], 4),
    }
    return ToolResult(
        data=data,
        summary=f"{symbol} MA{window}={data['ma']}，最新收盘 {data['last']}",
        source="plugin.tech_indicators.calc_ma",
        data_asof=quote.data_asof,
    )


def calc_macd(
    symbol: str | None = None,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    **_extra: Any,
) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_macd")
    if err is not None:
        return err
    symbol = code
    closes, quote = _closes(symbol)
    if len(closes) < slow + signal:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 MACD",
            source="plugin.tech_indicators.calc_macd",
            data_asof=quote.data_asof,
        )
    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)
    dif = [a - b for a, b in zip(ema_fast, ema_slow, strict=True)]
    dea = _ema(dif, signal)
    hist = [2 * (a - b) for a, b in zip(dif, dea, strict=True)]
    _touch(quote.data_asof)
    data = {
        "symbol": symbol,
        "dif": round(dif[-1], 4),
        "dea": round(dea[-1], 4),
        "hist": round(hist[-1], 4),
        "params": {"fast": fast, "slow": slow, "signal": signal},
    }
    return ToolResult(
        data=data,
        summary=(
            f"{symbol} MACD DIF={data['dif']} DEA={data['dea']} "
            f"HIST={data['hist']}（本地计算）"
        ),
        source="plugin.tech_indicators.calc_macd",
        data_asof=quote.data_asof,
    )


def calc_kdj(
    symbol: str | None = None,
    n: int = 9,
    k_period: int = 3,
    d_period: int = 3,
    **_extra: Any,
) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_kdj")
    if err is not None:
        return err
    symbol = code
    closes, quote = _closes(symbol)
    bars = quote.data.get("bars") or []
    n = max(2, int(n))
    if len(closes) < n + 2:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 KDJ",
            source="plugin.tech_indicators.calc_kdj",
            data_asof=quote.data_asof,
        )
    # Use close as proxy high/low for demo bars
    k, d = 50.0, 50.0
    j = 50.0
    for i in range(n - 1, len(closes)):
        window = closes[i - n + 1 : i + 1]
        low = min(window)
        high = max(window)
        rsv = 50.0 if high == low else (closes[i] - low) / (high - low) * 100
        k = (k * (k_period - 1) + rsv) / k_period
        d = (d * (d_period - 1) + k) / d_period
        j = 3 * k - 2 * d
    _touch(quote.data_asof)
    data = {
        "symbol": symbol,
        "k": round(k, 4),
        "d": round(d, 4),
        "j": round(j, 4),
        "n": n,
        "bar_count": len(bars),
    }
    return ToolResult(
        data=data,
        summary=f"{symbol} KDJ K={data['k']} D={data['d']} J={data['j']}（本地计算）",
        source="plugin.tech_indicators.calc_kdj",
        data_asof=quote.data_asof,
    )


def calc_bollinger(symbol: str | None = None, window: int = 20, num_std: float = 2.0, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_bollinger")
    if err is not None:
        return err
    symbol = code
    window = max(2, min(int(window), 120))
    closes, quote = _closes(symbol)
    if len(closes) < window:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算布林带",
            source="plugin.tech_indicators.calc_bollinger",
            data_asof=quote.data_asof,
        )
    seg = closes[-window:]
    mid = sum(seg) / window
    var = sum((x - mid) ** 2 for x in seg) / window
    std = var**0.5
    upper = mid + num_std * std
    lower = mid - num_std * std
    _touch(quote.data_asof)
    data = {
        "symbol": symbol,
        "window": window,
        "mid": round(mid, 4),
        "upper": round(upper, 4),
        "lower": round(lower, 4),
        "last": round(closes[-1], 4),
        "num_std": num_std,
    }
    return ToolResult(
        data=data,
        summary=(
            f"{symbol} 布林 BOLL mid={data['mid']} upper={data['upper']} "
            f"lower={data['lower']}（本地计算）"
        ),
        source="plugin.tech_indicators.calc_bollinger",
        data_asof=quote.data_asof,
    )


def calc_rsi(symbol: str | None = None, period: int = 12, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_rsi")
    if err is not None:
        return err
    symbol = code
    period = max(2, min(int(period), 60))
    closes, quote = _closes(symbol)
    if len(closes) < period + 2:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 RSI{period}",
            source="plugin.tech_indicators.calc_rsi",
            data_asof=quote.data_asof,
        )
    gains = []
    losses = []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    rsi = 100 - 100 / (1 + (ag / al if al else 1e9))
    _touch(quote.data_asof)
    data = {"symbol": symbol, "period": period, "rsi": round(rsi, 4), "last": round(closes[-1], 4)}
    return ToolResult(
        data=data,
        summary=f"{symbol} RSI{period}={data['rsi']}（本地计算）",
        source="plugin.tech_indicators.calc_rsi",
        data_asof=quote.data_asof,
    )


def calc_cci(symbol: str | None = None, period: int = 14, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_cci")
    if err is not None:
        return err
    symbol = code
    period = max(2, min(int(period), 60))
    closes, quote = _closes(symbol)
    bars = (quote.data or {}).get("bars") or []
    if len(closes) < period:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 CCI",
            source="plugin.tech_indicators.calc_cci",
            data_asof=quote.data_asof,
        )
    highs = [float(b.get("high") or b.get("close") or closes[i]) for i, b in enumerate(bars[-len(closes) :])]
    lows = [float(b.get("low") or b.get("close") or closes[i]) for i, b in enumerate(bars[-len(closes) :])]
    if len(highs) != len(closes):
        highs = closes
        lows = closes
    tp = [(highs[i] + lows[i] + closes[i]) / 3 for i in range(len(closes))]
    seg = tp[-period:]
    sma = sum(seg) / period
    md = sum(abs(x - sma) for x in seg) / period
    cci = (seg[-1] - sma) / (0.015 * md) if md else 0.0
    _touch(quote.data_asof)
    data = {"symbol": symbol, "period": period, "cci": round(cci, 4)}
    return ToolResult(
        data=data,
        summary=f"{symbol} CCI{period}={data['cci']}（本地计算）",
        source="plugin.tech_indicators.calc_cci",
        data_asof=quote.data_asof,
    )


def calc_mom(symbol: str | None = None, period: int = 10, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_mom")
    if err is not None:
        return err
    symbol = code
    period = max(1, min(int(period), 120))
    closes, quote = _closes(symbol)
    if len(closes) <= period:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 MOM",
            source="plugin.tech_indicators.calc_mom",
            data_asof=quote.data_asof,
        )
    mom = closes[-1] - closes[-1 - period]
    _touch(quote.data_asof)
    data = {"symbol": symbol, "period": period, "mom": round(mom, 4)}
    return ToolResult(
        data=data,
        summary=f"{symbol} MOM{period}={data['mom']}（本地计算）",
        source="plugin.tech_indicators.calc_mom",
        data_asof=quote.data_asof,
    )


def calc_wmsr(symbol: str | None = None, period: int = 10, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_wmsr")
    if err is not None:
        return err
    symbol = code
    period = max(2, min(int(period), 60))
    closes, quote = _closes(symbol)
    bars = (quote.data or {}).get("bars") or []
    if len(closes) < period:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 W%R",
            source="plugin.tech_indicators.calc_wmsr",
            data_asof=quote.data_asof,
        )
    highs = [float(b.get("high") or closes[i]) for i, b in enumerate(bars[-len(closes) :])] or closes
    lows = [float(b.get("low") or closes[i]) for i, b in enumerate(bars[-len(closes) :])] or closes
    if len(highs) != len(closes):
        highs, lows = closes, closes
    hi = max(highs[-period:])
    lo = min(lows[-period:])
    wr = -100 * (hi - closes[-1]) / (hi - lo) if hi != lo else -50.0
    _touch(quote.data_asof)
    data = {"symbol": symbol, "period": period, "wmsr": round(wr, 4)}
    return ToolResult(
        data=data,
        summary=f"{symbol} W%R{period}={data['wmsr']}（本地计算）",
        source="plugin.tech_indicators.calc_wmsr",
        data_asof=quote.data_asof,
    )


def calc_kst(symbol: str | None = None, **_extra: Any) -> ToolResult:
    code, err = require_symbol(symbol, source="plugin.tech_indicators.calc_kst")
    if err is not None:
        return err
    symbol = code
    closes, quote = _closes(symbol)
    if len(closes) < 50:
        return ToolResult(
            data={"error": "insufficient bars"},
            summary=f"{symbol} K 线不足以计算 KST",
            source="plugin.tech_indicators.calc_kst",
            data_asof=quote.data_asof,
        )

    def roc(p: int) -> list[float]:
        out = [0.0] * len(closes)
        for i in range(p, len(closes)):
            if closes[i - p]:
                out[i] = (closes[i] / closes[i - p] - 1.0) * 100
        return out

    def sma(series: list[float], w: int) -> list[float]:
        out = [0.0] * len(series)
        for i in range(w - 1, len(series)):
            out[i] = sum(series[i + 1 - w : i + 1]) / w
        return out

    kst = [
        sma(roc(10), 10)[i]
        + 2 * sma(roc(15), 10)[i]
        + 3 * sma(roc(20), 10)[i]
        + 4 * sma(roc(30), 15)[i]
        for i in range(len(closes))
    ]
    sig = sma(kst, 9)
    _touch(quote.data_asof)
    data = {"symbol": symbol, "kst": round(kst[-1], 4), "signal": round(sig[-1], 4)}
    return ToolResult(
        data=data,
        summary=f"{symbol} KST={data['kst']} signal={data['signal']}（本地计算）",
        source="plugin.tech_indicators.calc_kst",
        data_asof=quote.data_asof,
    )


class TechIndicatorsPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="tech_indicators",
        version="1.0.0",
        category="compute",
        description="MACD/KDJ/布林/均线本地计算，无外部依赖",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="calc_ma",
                description="计算简单移动平均线 MA。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "window": {"type": "integer", "default": 20},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_macd",
                description="计算 MACD（DIF/DEA/HIST）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "fast": {"type": "integer", "default": 12},
                        "slow": {"type": "integer", "default": 26},
                        "signal": {"type": "integer", "default": 9},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_kdj",
                description="计算 KDJ 指标。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "n": {"type": "integer", "default": 9},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_bollinger",
                description="计算布林带（中轨/上下轨）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "window": {"type": "integer", "default": 20},
                        "num_std": {"type": "number", "default": 2.0},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_rsi",
                description="计算 RSI。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "period": {"type": "integer", "default": 12},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_cci",
                description="计算 CCI。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "period": {"type": "integer", "default": 14},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_mom",
                description="计算动量 MOM。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "period": {"type": "integer", "default": 10},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_wmsr",
                description="计算威廉指标 W%R。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "period": {"type": "integer", "default": 10},
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="calc_kst",
                description="计算 KST 指标。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "calc_ma": calc_ma,
            "calc_macd": calc_macd,
            "calc_kdj": calc_kdj,
            "calc_bollinger": calc_bollinger,
            "calc_rsi": calc_rsi,
            "calc_cci": calc_cci,
            "calc_mom": calc_mom,
            "calc_wmsr": calc_wmsr,
            "calc_kst": calc_kst,
        }

    def healthcheck(self) -> bool:
        # Pure local math — do not hit market APIs during plugin health probe
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.tech_indicators",
            category="compute",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_ASOF,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail="本地计算，随行情输入刷新",
        )
