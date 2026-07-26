"""RSS connector — fetch feeds into ingest pipeline."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import httpx

from server.config import get_settings
from server.knowledge.ingest import enqueue_ingest, process_ingest_job
from server.storage.db import get_session_factory
from server.storage.models import IngestJob

logger = logging.getLogger(__name__)

# Official CLS native RSS / legacy nodeapi paths are retired (404 since ~2025–2026).
_DEAD_CLS_URL_RE = re.compile(
    r"cls\.cn/(?:node/?api/rss|nodeapi/)",
    re.IGNORECASE,
)


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


def _reject_dead_cls_url(url: str) -> None:
    if _DEAD_CLS_URL_RE.search(url or ""):
        raise RuntimeError(
            "财联社原生 RSS/旧 nodeapi 已下线（404）。"
            "请到 设置→新闻订阅 使用 RSSHub 路由（如 {BASE}/cls/telegraph）"
            "或改用中新网/华尔街见闻等原生源。"
        )


async def fetch_rss(url: str, *, limit: int = 10) -> list[dict[str, Any]]:
    _reject_dead_cls_url(url)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        content = resp.text
    root = ET.fromstring(content)
    items: list[dict[str, Any]] = []
    # RSS 2.0
    for item in root.findall(".//item")[:limit]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or url).strip()
        desc = _strip_html(item.findtext("description") or "")
        pub = item.findtext("pubDate")
        items.append(
            {
                "title": title or link,
                "body": f"{title}\n{desc}",
                "source": f"rss:{link}",
                "data_asof": pub,
                "symbols": re.findall(r"\b\d{6}\b", f"{title} {desc}"),
            }
        )
    # Atom
    if not items:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//{http://www.w3.org/2005/Atom}entry")[:limit]:
            title = (entry.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
            link_el = entry.find("{http://www.w3.org/2005/Atom}link")
            link = (link_el.get("href") if link_el is not None else url) or url
            summary = _strip_html(
                entry.findtext("{http://www.w3.org/2005/Atom}summary")
                or entry.findtext("{http://www.w3.org/2005/Atom}content")
                or ""
            )
            items.append(
                {
                    "title": title or link,
                    "body": f"{title}\n{summary}",
                    "source": f"rss:{link}",
                    "data_asof": entry.findtext("{http://www.w3.org/2005/Atom}updated"),
                    "symbols": re.findall(r"\b\d{6}\b", f"{title} {summary}"),
                }
            )
            _ = ns
    return items


async def _record_rss_failure(url: str, exc: BaseException) -> dict[str, Any]:
    """Persist a failed ingest_job without creating knowledge / demo rows."""
    jid = await enqueue_ingest(
        "rss",
        {
            "title": f"RSS 抓取失败: {url}",
            "body": "",
            "source": f"rss:fail:{url}",
            "data_asof": datetime.now(timezone.utc).isoformat(),
            "symbols": [],
            "meta": {"feed": url, "error": str(exc)[:500]},
        },
    )
    factory = get_session_factory()
    async with factory() as db:
        job = await db.get(IngestJob, jid)
        if job:
            job.status = "failed"
            job.attempts = max(int(job.attempts or 0), 1)
            job.last_error = f"RSS fetch failed: {exc}"[:1000]
            job.next_retry_at = None
            await db.commit()
    logger.warning("RSS fetch failed (no demo fallback): %s — %s", url, exc)
    return {
        "ok": False,
        "error": str(exc),
        "job_id": jid,
        "source": f"rss:fail:{url}",
        "demo": False,
    }


async def ingest_rss(url: str, *, limit: int = 10) -> list[dict[str, Any]]:
    settings = get_settings()
    try:
        items = await fetch_rss(url, limit=limit)
    except Exception as exc:  # noqa: BLE001
        if settings.demo_tools:
            # Demo fallback only when ALPHAFLOW_DEMO_TOOLS=true
            now = datetime.now(timezone.utc).isoformat()
            items = [
                {
                    "title": "演示 RSS：贵州茅台(600519) 白酒景气度观察",
                    "body": (
                        "【演示资讯】贵州茅台 600519 白酒行业景气度与估值讨论。"
                        "本条由平台在 RSS 不可达时注入，仍走完整入库流水线。"
                    ),
                    "source": f"rss:demo:{url}",
                    "data_asof": now,
                    "symbols": ["600519"],
                }
            ]
        else:
            fail = await _record_rss_failure(url, exc)
            return [fail]

    if not items:
        if settings.demo_tools:
            now = datetime.now(timezone.utc).isoformat()
            items = [
                {
                    "title": "演示 RSS：空 feed 占位",
                    "body": "【演示资讯】RSS 返回空条目时的占位内容。",
                    "source": f"rss:demo:{url}",
                    "data_asof": now,
                    "symbols": [],
                }
            ]
        else:
            fail = await _record_rss_failure(url, RuntimeError("RSS feed empty"))
            return [fail]

    results = []
    for it in items:
        jid = await enqueue_ingest(
            "rss",
            {
                "title": it["title"],
                "body": it["body"],
                "source": it["source"],
                "data_asof": it.get("data_asof") or datetime.now(timezone.utc).isoformat(),
                "symbols": it.get("symbols") or [],
                "meta": {"feed": url},
            },
        )
        results.append(await process_ingest_job(jid))
    return results
