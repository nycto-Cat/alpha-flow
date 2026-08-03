"""Code-drawn charts for WeChat commentary (cover + per-stock)."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib import font_manager
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from server.config import ROOT_DIR
from server.storage.db import get_session_factory
from server.storage.models import StockDaily

logger = logging.getLogger(__name__)

# Theme colors
BG_DARK = "#1A1712"
GOLD = "#C9A254"
TEXT_LIGHT = "#E3DCC8"
UP_COLOR = "#C2453A"
DOWN_COLOR = "#3E7A5E"
LINE_COLOR = "#1A1712"

PUBLISH_IMG_DIR = ROOT_DIR / "data" / "publish"


def _pick_font(size: int = 14) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "SimHei",
        "Arial Unicode MS",
    )
    for name in candidates:
        try:
            path = font_manager.findfont(name, fallback_to_default=False)
            if path and Path(path).exists():
                return ImageFont.truetype(path, size=size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


def _setup_mpl_font() -> str | None:
    for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei"):
        try:
            path = font_manager.findfont(name, fallback_to_default=False)
            if path and Path(path).exists():
                plt.rcParams["font.sans-serif"] = [name]
                plt.rcParams["axes.unicode_minus"] = False
                return name
        except Exception:  # noqa: BLE001
            continue
    return None


async def _load_daily_bars(symbol: str, *, limit: int = 60) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(StockDaily)
                .where(StockDaily.symbol == symbol, StockDaily.close.is_not(None))
                .order_by(StockDaily.trade_date.desc())
                .limit(limit)
            )
        ).scalars().all()
    rows = list(reversed(rows))
    return [
        {
            "trade_date": r.trade_date,
            "close": float(r.close) if r.close is not None else None,
            "change_pct": float(r.change_pct) if r.change_pct is not None else None,
            "volume": float(r.volume) if r.volume is not None else None,
        }
        for r in rows
    ]


def render_cover(
    out_path: Path,
    *,
    pub_date: date,
    n_bullish: int,
    hit_rate: float | None,
    csi300_chg: float | None,
) -> Path:
    """900×383 cover card (2.35:1)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 900, 383
    img = Image.new("RGB", (w, h), BG_DARK)
    draw = ImageDraw.Draw(img)
    title_font = _pick_font(36)
    sub_font = _pick_font(18)
    badge_font = _pick_font(16)

    draw.text((40, 36), "AlphaFlow 量化实验日报", fill=GOLD, font=title_font)

    hit_txt = f"{hit_rate * 100:.1f}%" if hit_rate is not None else "—"
    csi_txt = f"{csi300_chg:+.2f}%" if csi300_chg is not None else "—"
    badges = [
        (f"看多 {n_bullish} 只", 40),
        (f"昨日命中率 {hit_txt}", 320),
        (f"沪深300 {csi_txt}", 600),
    ]
    for label, x in badges:
        draw.rounded_rectangle((x, 120, x + 240, 180), radius=8, outline=GOLD, width=1)
        draw.text((x + 16, 142), label, fill=TEXT_LIGHT, font=badge_font)

    draw.text((40, 260), pub_date.isoformat(), fill=TEXT_LIGHT, font=sub_font)
    draw.text((40, 300), "AI 生成 · 量化实验记录", fill=GOLD, font=sub_font)
    img.save(out_path, format="PNG")
    return out_path


async def render_stock_chart(
    out_path: Path,
    *,
    symbol: str,
    name: str,
    as_of: date | None = None,
) -> Path | None:
    """900×500 white-background stock chart with volume sub-panel."""
    bars = await _load_daily_bars(symbol)
    if len(bars) < 2:
        logger.warning("render_stock_chart: insufficient data for %s", symbol)
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)
    _setup_mpl_font()
    dates = [b["trade_date"] for b in bars]
    closes = [b["close"] for b in bars]
    volumes = [b["volume"] or 0 for b in bars]
    colors = [
        UP_COLOR if (b["change_pct"] or 0) >= 0 else DOWN_COLOR for b in bars
    ]
    as_of = as_of or dates[-1]

    fig, (ax_price, ax_vol) = plt.subplots(
        2, 1, figsize=(9, 5), gridspec_kw={"height_ratios": [3, 1]}, facecolor="white"
    )
    ax_price.plot(dates, closes, color=LINE_COLOR, linewidth=1.5)
    ax_price.scatter([dates[-1]], [closes[-1]], color=GOLD, s=40, zorder=5)
    ax_price.set_title(f"{name} ({symbol})", fontsize=14, color=LINE_COLOR, loc="left")
    ax_price.grid(True, alpha=0.2)
    ax_price.set_ylabel("Close")

    ax_vol.bar(dates, volumes, color=colors, width=0.8)
    ax_vol.set_ylabel("Vol")
    for ax in (ax_price, ax_vol):
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
        ax.tick_params(labelsize=8)

    label = f"数据截至 {as_of.isoformat()} · AI 生成"
    fig.text(0.98, 0.98, label, ha="right", va="top", fontsize=8, color="#666")
    fig.tight_layout()
    fig.savefig(out_path, dpi=100, facecolor="white", bbox_inches="tight")
    plt.close(fig)
    return out_path


async def render_charts(
    facts: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, str]:
    """Render cover + per-stock charts; return key → local path."""
    base = PUBLISH_IMG_DIR / run_id
    base.mkdir(parents=True, exist_ok=True)
    images: dict[str, str] = {}

    pub_date = date.fromisoformat(str(facts["pub_date"])[:10])
    cover_path = base / "cover.png"
    render_cover(
        cover_path,
        pub_date=pub_date,
        n_bullish=int(facts.get("n_bullish") or 0),
        hit_rate=facts.get("yesterday_hit_rate"),
        csi300_chg=facts.get("csi300_chg_pct"),
    )
    images["cover"] = str(cover_path)

    for stock in facts.get("stocks") or []:
        sym = str(stock.get("symbol") or "")
        if not sym:
            continue
        chart_path = base / f"{sym}.png"
        result = await render_stock_chart(
            chart_path,
            symbol=sym,
            name=str(stock.get("name") or sym),
            as_of=pub_date,
        )
        if result:
            images[sym] = str(result)
    return images
