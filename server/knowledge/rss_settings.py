"""PG-backed RSS feed settings (hot-read; no .env / no restart)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select

from server.research.app_settings import get_setting, upsert_setting
from server.storage.db import get_session_factory
from server.storage.models import DataSourceStatus

KEY_RSS_FEEDS = "news.rss_feeds"
GROUP_NEWS = "news"
LABEL_RSS_FEEDS = "新闻 RSS 订阅源"

DEFAULT_RSSHUB_BASE = "http://127.0.0.1:1200"
DEFAULT_PER_FEED_LIMIT = 10
MAX_FEEDS = 50

_DEFAULT_RSS_CONFIG: dict[str, Any] = {
    "rsshub_base": DEFAULT_RSSHUB_BASE,
    "per_feed_limit": DEFAULT_PER_FEED_LIMIT,
    "feeds": [],
}

# Templates: native URLs are absolute; RSSHub routes use {BASE}
_RECOMMENDED_TEMPLATES: list[dict[str, str]] = [
    {
        "name": "中新网财经",
        "url": "https://www.chinanews.com/rss/finance.xml",
        "category": "快讯",
        "kind": "native",
    },
    {
        "name": "FT中文网",
        "url": "https://www.ftchinese.com/rss/news",
        "category": "快讯",
        "kind": "native",
    },
    {
        "name": "华尔街见闻",
        "url": "https://dedicated.wallstreetcn.com/rss.xml",
        "category": "快讯",
        "kind": "native",
    },
    {
        "name": "财联社电报",
        "url": "{BASE}/cls/telegraph",
        "category": "快讯",
        "kind": "rsshub",
    },
    {
        "name": "财联社看盘",
        "url": "{BASE}/cls/telegraph/watch",
        "category": "快讯",
        "kind": "rsshub",
    },
    {
        "name": "金十重要",
        "url": "{BASE}/jin10/important/1",
        "category": "快讯",
        "kind": "rsshub",
    },
    {
        "name": "华尔街见闻要闻",
        "url": "{BASE}/wallstreetcn/news/global",
        "category": "要闻",
        "kind": "rsshub",
    },
    {
        "name": "财联社深度股市",
        "url": "{BASE}/cls/depth/1003",
        "category": "深度",
        "kind": "rsshub",
    },
    {
        "name": "智通财经",
        "url": "{BASE}/zhitongcaijing",
        "category": "快讯",
        "kind": "rsshub",
    },
    {
        "name": "雪球热帖",
        "url": "{BASE}/xueqiu/hots",
        "category": "社区",
        "kind": "rsshub",
    },
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_http_url(url: str) -> bool:
    try:
        p = urlparse((url or "").strip())
    except Exception:  # noqa: BLE001
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def feed_status_source(name: str) -> str:
    return f"rss:{(name or '').strip()}"[:128]


def default_rss_config() -> dict[str, Any]:
    return {
        "rsshub_base": DEFAULT_RSSHUB_BASE,
        "per_feed_limit": DEFAULT_PER_FEED_LIMIT,
        "feeds": [],
    }


def validate_rss_config(value: dict[str, Any]) -> dict[str, Any]:
    """Normalize + validate; raise ValueError on bad input."""
    if not isinstance(value, dict):
        raise ValueError("配置必须是对象")

    base = str(value.get("rsshub_base") or DEFAULT_RSSHUB_BASE).strip().rstrip("/")
    if not _is_http_url(base):
        raise ValueError("rsshub_base 必须是合法的 http(s) URL")

    try:
        limit = int(value.get("per_feed_limit") if value.get("per_feed_limit") is not None else DEFAULT_PER_FEED_LIMIT)
    except (TypeError, ValueError) as exc:
        raise ValueError("per_feed_limit 必须是整数") from exc
    if limit < 1 or limit > 50:
        raise ValueError("per_feed_limit 必须在 1–50")

    raw_feeds = value.get("feeds")
    if raw_feeds is None:
        raw_feeds = []
    if not isinstance(raw_feeds, list):
        raise ValueError("feeds 必须是数组")
    if len(raw_feeds) > MAX_FEEDS:
        raise ValueError(f"feeds 总数不能超过 {MAX_FEEDS}")

    seen: set[str] = set()
    feeds: list[dict[str, Any]] = []
    for i, item in enumerate(raw_feeds):
        if not isinstance(item, dict):
            raise ValueError(f"feeds[{i}] 必须是对象")
        name = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        category = str(item.get("category") or "").strip() or "快讯"
        enabled = bool(item.get("enabled", True))
        if not name:
            raise ValueError(f"feeds[{i}].name 必填")
        if not url:
            raise ValueError(f"feeds[{i}].url 必填")
        if not _is_http_url(url):
            raise ValueError(f"feeds[{i}].url 必须以 http:// 或 https:// 开头")
        key = name.casefold()
        if key in seen:
            raise ValueError(f"订阅源名称重复：{name}")
        seen.add(key)
        feeds.append(
            {
                "name": name,
                "url": url,
                "category": category,
                "enabled": enabled,
            }
        )

    return {
        "rsshub_base": base,
        "per_feed_limit": limit,
        "feeds": feeds,
    }


def recommended_feeds(rsshub_base: str | None = None) -> list[dict[str, Any]]:
    """Built-in templates; RSSHub routes resolve {BASE} with rsshub_base."""
    base = (rsshub_base or DEFAULT_RSSHUB_BASE).strip().rstrip("/")
    out: list[dict[str, Any]] = []
    for t in _RECOMMENDED_TEMPLATES:
        url = t["url"].replace("{BASE}", base)
        out.append(
            {
                "name": t["name"],
                "url": url,
                "category": t["category"],
                "kind": t["kind"],
                "enabled": True,
            }
        )
    return out


async def get_rss_config() -> dict[str, Any]:
    """Hot-read; missing row → default empty feeds (no placeholder URLs)."""
    row = await get_setting(KEY_RSS_FEEDS)
    raw = default_rss_config()
    if row and isinstance(row.get("value"), dict):
        raw.update(row["value"])
        if not isinstance(raw.get("feeds"), list):
            raw["feeds"] = []
    # Soft-normalize without raising (bad rows still readable in UI)
    try:
        return validate_rss_config(raw)
    except ValueError:
        return {
            "rsshub_base": str(raw.get("rsshub_base") or DEFAULT_RSSHUB_BASE).strip()
            or DEFAULT_RSSHUB_BASE,
            "per_feed_limit": int(raw.get("per_feed_limit") or DEFAULT_PER_FEED_LIMIT),
            "feeds": list(raw.get("feeds") or []) if isinstance(raw.get("feeds"), list) else [],
        }


async def save_rss_config(value: dict[str, Any]) -> dict[str, Any]:
    normalized = validate_rss_config(value)
    saved = await upsert_setting(
        KEY_RSS_FEEDS,
        normalized,
        group=GROUP_NEWS,
        label=LABEL_RSS_FEEDS,
    )
    return saved


async def record_feed_success(name: str, *, url: str, ok_count: int) -> None:
    now = _now()
    source = feed_status_source(name)
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(DataSourceStatus, source)
        detail = {
            "feed_name": name,
            "feed_url": url,
            "consecutive_failures": 0,
            "last_error": None,
            "last_ok_count": ok_count,
        }
        if row is None:
            db.add(
                DataSourceStatus(
                    source=source,
                    category="news",
                    last_success_at=now,
                    last_data_asof=now,
                    threshold_min=60,
                    status="fresh",
                    detail=detail,
                )
            )
        else:
            row.category = "news"
            row.last_success_at = now
            row.last_data_asof = now
            row.status = "fresh"
            row.detail = {**(row.detail or {}), **detail}
            row.updated_at = now
        await db.commit()


async def record_feed_failure(name: str, *, url: str, error: str) -> int:
    """Increment consecutive failures; return new count."""
    now = _now()
    source = feed_status_source(name)
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(DataSourceStatus, source)
        prev = 0
        if row and isinstance(row.detail, dict):
            try:
                prev = int(row.detail.get("consecutive_failures") or 0)
            except (TypeError, ValueError):
                prev = 0
        streak = prev + 1
        detail = {
            "feed_name": name,
            "feed_url": url,
            "consecutive_failures": streak,
            "last_error": (error or "")[:500],
        }
        status = "down" if streak >= 3 else "stale"
        if row is None:
            db.add(
                DataSourceStatus(
                    source=source,
                    category="news",
                    last_success_at=None,
                    last_data_asof=None,
                    threshold_min=60,
                    status=status,
                    detail=detail,
                )
            )
        else:
            row.category = "news"
            row.status = status
            row.detail = {**(row.detail or {}), **detail}
            row.updated_at = now
        await db.commit()
    return streak


async def list_rss_feed_statuses() -> dict[str, dict[str, Any]]:
    """Map feed name → runtime status from data_source_status (rss:*)."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(DataSourceStatus).where(DataSourceStatus.source.like("rss:%"))
            )
        ).scalars().all()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        detail = dict(r.detail or {})
        name = str(detail.get("feed_name") or r.source.removeprefix("rss:"))
        try:
            streak = int(detail.get("consecutive_failures") or 0)
        except (TypeError, ValueError):
            streak = 0
        out[name] = {
            "source": r.source,
            "status": r.status,
            "last_success_at": r.last_success_at.isoformat() if r.last_success_at else None,
            "last_data_asof": r.last_data_asof.isoformat() if r.last_data_asof else None,
            "consecutive_failures": streak,
            "last_error": detail.get("last_error"),
            "feed_url": detail.get("feed_url"),
        }
    return out
