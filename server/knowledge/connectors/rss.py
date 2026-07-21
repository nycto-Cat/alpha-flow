"""RSS connector — fetch feeds into ingest pipeline."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import httpx

from server.knowledge.ingest import enqueue_ingest, process_ingest_job


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


async def fetch_rss(url: str, *, limit: int = 10) -> list[dict[str, Any]]:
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


async def ingest_rss(url: str, *, limit: int = 10) -> list[dict[str, Any]]:
    try:
        items = await fetch_rss(url, limit=limit)
    except Exception:
        # Demo fallback when feed unreachable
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
