"""announcement_crawler — 巨潮资讯首选官方公告源（active）。"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from server.core.tools import ToolResult, require_symbol
from server.market import cninfo as cn
from server.market.org_map import get_org_map_sync
from server.market.symbol_sources import normalize_symbol
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

logger = logging.getLogger(__name__)

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None

MAJOR_CATEGORIES = {"重大事项", "业绩预告", "年报", "半年报", "分红"}


def _touch(asof: datetime | None = None) -> None:
    global _LAST_SUCCESS, _LAST_ASOF
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = asof or _LAST_SUCCESS


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_pdf_text(raw: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(raw))
        parts: list[str] = []
        for page in reader.pages[:40]:
            t = page.extract_text() or ""
            if t.strip():
                parts.append(t)
        text = "\n".join(parts).strip()
        if text:
            return text
    except Exception as exc:  # noqa: BLE001
        logger.info("pypdf extract soft-fail: %s", exc)
    return ""


def _compress_summary(symbol: str, days: int, items: list[dict[str, Any]], source: str) -> str:
    n = len(items)
    if n == 0:
        return f"{symbol} 近{days}天公告 0 条 [{source}]"
    counts = Counter(str(x.get("category") or "其他") for x in items)
    # prioritize interesting cats in summary
    order = ["业绩预告", "年报", "半年报", "季报", "重大事项", "分红", "其他"]
    bits: list[str] = []
    for k in order:
        if counts.get(k):
            bits.append(f"{counts[k]} 条{k}")
    for k, v in counts.items():
        if k not in order:
            bits.append(f"{v} 条{k}")
    detail = "、".join(bits[:6])
    return f"近{days}天公告 {n} 条：{detail} [{source}]"


def _query_cninfo(symbol: str, days: int, category: str | None) -> dict[str, Any]:
    org = get_org_map_sync(symbol)
    payload = cn.query_announcements_cninfo(
        symbol,
        org_id=org["org_id"],
        days=days,
        category=category,
    )
    payload["org_name"] = org.get("name") or ""
    payload["org_cached"] = bool(org.get("cached"))
    return payload


def query_announcements(
    symbol: str | None = None,
    days: int = 30,
    category: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """List announcements: cninfo primary → sina HTML fallback."""
    code_in, err = require_symbol(symbol, source="cninfo.hisAnnouncement")
    if err is not None:
        return err
    code = normalize_symbol(code_in)
    days = max(1, min(int(days or 30), 365))
    cat = (category or None) and str(category).strip() or None
    errors: list[str] = []

    try:
        payload = _query_cninfo(code, days, cat)
        items = list(payload.get("items") or [])
        asof = _now()
        _touch(asof)
        return ToolResult(
            data={
                "symbol": code,
                "days": days,
                "category": cat,
                "items": items,
                "total": payload.get("total") or len(items),
                "org_id": payload.get("org_id"),
                "fallback": False,
                "errors": errors,
            },
            summary=_compress_summary(code, days, items, "cninfo"),
            source="cninfo.hisAnnouncement",
            data_asof=asof,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cninfo: {exc}")
        logger.info("cninfo announcements soft-fail %s: %s", code, exc)

    try:
        items = cn.fetch_sina_bulletins(code, days=days, limit=40)
        if cat:
            items = [x for x in items if cat in str(x.get("category") or "") or cat in str(x.get("title") or "")]
        asof = _now()
        _touch(asof)
        return ToolResult(
            data={
                "symbol": code,
                "days": days,
                "category": cat,
                "items": items,
                "total": len(items),
                "fallback": True,
                "errors": errors,
            },
            summary=_compress_summary(code, days, items, "sina.bulletin")
            + ("；巨潮不可用已降级" if errors else ""),
            source="sina.bulletin",
            data_asof=asof,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sina: {exc}")

    asof = _now()
    return ToolResult(
        data={
            "symbol": code,
            "days": days,
            "category": cat,
            "items": [],
            "total": 0,
            "ok": False,
            "error": "；".join(errors) or "公告源全部不可用",
            "errors": errors,
        },
        summary=f"{code} 公告暂不可用：{'；'.join(errors) or '未知错误'}",
        source="announcement.unavailable",
        data_asof=asof,
    )


def query_disclosure_schedule(symbol: str | None = None, **_extra: Any) -> ToolResult:
    """Future disclosure appointments: cninfo 业绩预告 + 同花顺/东财预约披露。"""
    code_in, err = require_symbol(symbol, source="announcement.disclosure_schedule")
    if err is not None:
        return err
    code = normalize_symbol(code_in)
    errors: list[str] = []
    items: list[dict[str, Any]] = []
    sources_ok: list[str] = []

    # 1) Recent 业绩预告 from cninfo (often contain expected report timing in title)
    try:
        yg = _query_cninfo(code, days=180, category="业绩预告")
        for it in yg.get("items") or []:
            items.append(
                {
                    "kind": "业绩预告公告",
                    "title": it.get("title"),
                    "published_at": it.get("published_at"),
                    "expected_hint": it.get("title"),
                    "pdf_url": it.get("pdf_url"),
                    "source": "cninfo",
                }
            )
        if yg.get("items"):
            sources_ok.append("cninfo.业绩预告")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cninfo业绩预告: {exc}")

    # 2) 东财预约披露（按近邻报告期查 yysj，筛出未披露/近期预约）
    try:
        import akshare as ak
        from datetime import date, timedelta

        today = date.today()
        y = today.year
        # 只查邻近 2 个报告期，避免 overview 超时
        if today.month <= 4:
            period_dates = [f"{y - 1}1231", f"{y}0331"]
        elif today.month <= 8:
            period_dates = [f"{y}0331", f"{y}0630"]
        elif today.month <= 11:
            period_dates = [f"{y}0630", f"{y}0930"]
        else:
            period_dates = [f"{y}0930", f"{y}1231"]
        seen_titles: set[str] = set()
        for ds in period_dates:
            try:
                df = ak.stock_yysj_em(date=ds)
            except Exception:  # noqa: BLE001
                continue
            if df is None or df.empty:
                continue
            sub = df[df["股票代码"].astype(str).str.zfill(6) == code]
            for _, row in sub.iterrows():
                first = row.get("首次预约时间")
                actual = row.get("实际披露时间")
                title = f"预计披露{ds[:4]}年{_period_label(ds[4:])}"
                if title in seen_titles:
                    continue
                # Prefer upcoming (no actual) or very recent actual
                keep = False
                try:
                    if actual is None or (hasattr(actual, "year") is False and str(actual) in ("NaT", "nan", "None", "")):
                        keep = True
                    else:
                        ad = actual if hasattr(actual, "year") else date.fromisoformat(str(actual)[:10])
                        if ad >= today - timedelta(days=90):
                            keep = True
                except Exception:  # noqa: BLE001
                    keep = True
                if not keep:
                    continue
                seen_titles.add(title)
                items.append(
                    {
                        "kind": "预约披露",
                        "report_period": ds,
                        "title": title,
                        "first_appointment": str(first)[:10] if first is not None else None,
                        "actual_disclosure": (
                            None
                            if actual is None or str(actual) in ("NaT", "nan", "None", "")
                            else str(actual)[:10]
                        ),
                        "published_at": str(first)[:10] if first is not None else None,
                        "source": "eastmoney.yysj",
                    }
                )
        if any(x.get("source") == "eastmoney.yysj" for x in items):
            sources_ok.append("eastmoney.yysj")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"预约披露: {exc}")

    asof = _now()
    if not items and errors:
        return ToolResult(
            data={
                "symbol": code,
                "items": [],
                "ok": False,
                "unavailable": True,
                "error": "；".join(errors),
                "errors": errors,
            },
            summary=f"{code} 披露预约暂不可用：{'；'.join(errors)}",
            source="disclosure.unavailable",
            data_asof=asof,
        )

    _touch(asof)
    src = "+".join(sources_ok) if sources_ok else "disclosure.empty"
    summary = (
        f"{code} 披露预约/业绩预告相关 {len(items)} 条"
        if items
        else f"{code} 暂无披露预约记录"
    )
    if errors:
        summary += f"（部分源失败：{'；'.join(errors[:2])}）"
    return ToolResult(
        data={
            "symbol": code,
            "items": items,
            "ok": True,
            "errors": errors,
            "sources": sources_ok,
        },
        summary=summary + f" [{src}]",
        source=src,
        data_asof=asof,
    )


def _period_label(md: str) -> str:
    return {"0331": "一季报", "0630": "中报", "0930": "三季报", "1231": "年报"}.get(md, "报告")


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    """Run async function from sync ToolHandler in a fresh event loop/thread."""
    import asyncio
    import concurrent.futures

    def _runner() -> Any:
        return asyncio.run(async_fn(*args, **kwargs))

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_runner).result(timeout=120)


def fetch_announcement_pdf(url: str = "", *, symbol: str | None = None, title: str | None = None, **_extra: Any) -> ToolResult:
    """Download PDF → knowledge auto-ingest pipeline. source=cninfo.{announcementId}."""
    pdf_url = str(url or _extra.get("pdf_url") or "").strip()
    if not pdf_url:
        return ToolResult(
            data={"ok": False, "error": "missing url"},
            summary="fetch_announcement_pdf 缺少 url",
            source="cninfo.pdf",
            data_asof=_now(),
        )

    m = re.search(r"/(\d{6,})\.PDF", pdf_url, flags=re.I)
    ann_id = m.group(1) if m else re.sub(r"\W+", "", pdf_url)[-16:]
    source = f"cninfo.{ann_id}"
    code = normalize_symbol(symbol) if symbol else ""
    if not code:
        # try extract from common query args / path
        m2 = re.search(r"(?:stock|code)[=/](\d{6})", pdf_url)
        code = m2.group(1) if m2 else ""

    try:
        raw = cn.download_pdf_bytes(pdf_url)
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"ok": False, "error": str(exc), "url": pdf_url},
            summary=f"PDF 下载失败：{exc}",
            source=source,
            data_asof=_now(),
        )

    text = _parse_pdf_text(raw)
    ann_title = (title or f"公告 {ann_id}").strip()
    if not text:
        text = (
            f"【公告 PDF】{ann_title}\n"
            f"标的 {code or '未知'}；链接 {pdf_url}。\n"
            "正文为扫描件或解析失败，仅保留标题与元数据入库。"
        )
    else:
        text = f"【公告】{ann_title}\n标的 {code}\n来源 {pdf_url}\n\n{text[:50000]}"

    # Sync ingest via dedicated thread + fresh event loop
    from server.knowledge.ingest import ingest_document
    from server.memory import graph as kg

    async def _ingest() -> dict[str, Any]:
        result = await ingest_document(
            title=ann_title[:512],
            body=text,
            source=source,
            source_type="announcement",
            data_asof=_now(),
            symbols=[code] if code else [],
            meta={"pdf_url": pdf_url, "announcement_id": ann_id, "plugin": "announcement_crawler"},
        )
        try:
            if code:
                company = f"公司_{code}"
                event_name = f"公告_{ann_id}" if ann_id else ann_title[:60]
                kg.merge_node("Company", company, {"symbol": code})
                kg.merge_node(
                    "Event",
                    event_name,
                    {"source": source, "kind": "announcement", "title": ann_title, "pdf_url": pdf_url},
                )
                kg.merge_rel(
                    "Company",
                    company,
                    "DISCLOSES",
                    "Event",
                    event_name,
                    {"source": source},
                )
                result["graph_link"] = {"company": company, "event": event_name, "rel": "DISCLOSES"}
        except Exception as gexc:  # noqa: BLE001
            logger.info("announcement graph link soft-fail: %s", gexc)
        return result

    try:
        ingested = _run_async(_ingest)
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"ok": False, "error": str(exc), "url": pdf_url},
            summary=f"公告入库失败：{exc}",
            source=source,
            data_asof=_now(),
        )

    asof = _now()
    _touch(asof)
    deduped = bool(ingested.get("deduped"))
    return ToolResult(
        data={
            "ok": True,
            "url": pdf_url,
            "announcement_id": ann_id,
            "knowledge_id": ingested.get("id"),
            "deduped": deduped,
            "chunks": ingested.get("chunks"),
            "graph": ingested.get("graph"),
            "graph_link": ingested.get("graph_link"),
        },
        summary=(
            f"公告已{'去重跳过' if deduped else '入库'}：{ann_title[:40]} "
            f"（knowledge={ingested.get('id')}）[{source}]"
        ),
        source=source,
        data_asof=asof,
    )


def is_major_announcement(item: dict[str, Any]) -> bool:
    cat = str(item.get("category") or "")
    title = str(item.get("title") or "")
    if cat in MAJOR_CATEGORIES:
        return True
    keys = ("重大", "业绩预告", "年报", "半年度报告", "分红", "重组", "收购")
    return any(k in title for k in keys)


class AnnouncementCrawlerPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="announcement_crawler",
        version="1.0.0",
        category="data",
        description="巨潮资讯官方公告（查询/披露预约/PDF 入库）",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_announcements",
                description="查询个股近期交易所公告（巨潮首选，含标题/日期/分类/PDF 链接）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string", "description": "6 位股票代码"},
                        "days": {"type": "integer", "default": 30, "description": "回看天数"},
                        "category": {
                            "type": "string",
                            "description": "可选：年报/半年报/季报/业绩预告/重大事项/分红",
                        },
                    },
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="query_disclosure_schedule",
                description="查询未来/近期财报披露预约与业绩预告。",
                parameters={
                    "type": "object",
                    "properties": {"symbol": {"type": "string"}},
                    "required": ["symbol"],
                },
            ),
            Tool(
                name="fetch_announcement_pdf",
                description="下载公告 PDF 并写入知识库自动入库流水线（解析→切分→Milvus→图谱）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "PDF 直链"},
                        "symbol": {"type": "string"},
                        "title": {"type": "string"},
                    },
                    "required": ["url"],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "query_announcements": query_announcements,
            "query_disclosure_schedule": query_disclosure_schedule,
            "fetch_announcement_pdf": fetch_announcement_pdf,
        }

    def healthcheck(self) -> bool:
        try:
            rows = cn.top_search("300750", max_num=3)
            return bool(rows)
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        if _LAST_SUCCESS is None:
            return FreshnessReport(
                source="plugin.announcement_crawler",
                category="announcement",
                status="n/a",
                detail="尚未成功调用",
            )
        age = (_now() - _LAST_SUCCESS).total_seconds() / 60.0
        status = "fresh" if age <= 24 * 60 else "stale"
        return FreshnessReport(
            source="plugin.announcement_crawler",
            category="announcement",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_ASOF,
            status=status,
            detail=f"last_success {_LAST_SUCCESS.isoformat()}",
        )
