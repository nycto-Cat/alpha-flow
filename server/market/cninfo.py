"""巨潮资讯 (cninfo.com.cn) httpx client — orgId resolve + announcement query."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from server.market.symbol_sources import normalize_symbol

logger = logging.getLogger(__name__)

CNINFO_BASE = "https://www.cninfo.com.cn"
STATIC_PDF = "https://static.cninfo.com.cn/"
TOP_SEARCH = f"{CNINFO_BASE}/new/information/topSearch/query"
HIS_QUERY = f"{CNINFO_BASE}/new/hisAnnouncement/query"

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": f"{CNINFO_BASE}/new/commonUrl/pageOfSearch?url=disclosure/list/search",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}

# 用户可读分类 → 巨潮 category 参数（沪深共用后缀 _szsh）
CATEGORY_MAP: dict[str, str] = {
    "年报": "category_ndbg_szsh;",
    "半年报": "category_bndbg_szsh;",
    "季报": "category_yjdbg_szsh;category_sjdbg_szsh;",
    "一季报": "category_yjdbg_szsh;",
    "三季报": "category_sjdbg_szsh;",
    "业绩预告": "category_yjygjxz_szsh;",
    "重大事项": "category_zdsx_szsh;",
    "分红": "category_qyfph_szsh;",
}

# 标题关键词兜底归类（巨潮 announcementTypeName 常为空）
_TITLE_CAT_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("年报", ("年度报告", "年报")),
    ("半年报", ("半年度报告", "半年报", "中期报告")),
    ("季报", ("一季度报告", "三季度报告", "季度报告", "季报")),
    ("业绩预告", ("业绩预告", "业绩快报", "业绩预增", "业绩预减", "预计")),
    ("分红", ("利润分配", "分红", "派息", "送转")),
    ("重大事项", ("重大", "重组", "收购", "回购", "股权激励", "减持", "增持")),
]


def cninfo_column(symbol: str) -> str:
    """szse for 0/3/1/8/4 prefix; sse for 6xx."""
    code = normalize_symbol(symbol)
    if code.startswith(("6", "9")):
        return "sse"
    return "szse"


def classify_title(title: str, hint: str | None = None) -> str:
    if hint and str(hint).strip():
        return str(hint).strip()
    t = title or ""
    for label, keys in _TITLE_CAT_RULES:
        if any(k in t for k in keys):
            return label
    return "其他"


def resolve_category_param(category: str | None) -> str:
    if not category:
        return ""
    cat = str(category).strip()
    if cat in CATEGORY_MAP:
        return CATEGORY_MAP[cat]
    if cat.startswith("category_"):
        return cat if cat.endswith(";") else f"{cat};"
    # fuzzy
    for k, v in CATEGORY_MAP.items():
        if k in cat or cat in k:
            return v
    return ""


def _ms_to_iso(ms: Any) -> str | None:
    try:
        v = int(ms)
        if v > 1e12:
            v = v / 1000.0
        return datetime.fromtimestamp(v, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return None


def top_search(keyword: str, *, max_num: int = 10) -> list[dict[str, Any]]:
    """POST topSearch — returns list with code/orgId/zwjc."""
    with httpx.Client(timeout=12.0, headers=_HTTP_HEADERS, follow_redirects=True) as client:
        r = client.post(
            TOP_SEARCH,
            data={"keyWord": str(keyword).strip(), "maxNum": str(max_num)},
        )
        r.raise_for_status()
        payload = r.json()
    if not isinstance(payload, list):
        raise RuntimeError(f"cninfo topSearch unexpected: {type(payload)}")
    return [x for x in payload if isinstance(x, dict)]


def resolve_org_id_remote(symbol: str) -> dict[str, Any]:
    code = normalize_symbol(symbol)
    rows = top_search(code, max_num=15)
    for row in rows:
        if str(row.get("code") or "") == code and row.get("orgId"):
            return {
                "symbol": code,
                "org_id": str(row["orgId"]),
                "name": str(row.get("zwjc") or row.get("name") or ""),
                "market": str(row.get("category") or row.get("type") or ""),
                "source": "cninfo.topSearch",
            }
    # fallback: first A-share-ish hit
    for row in rows:
        if row.get("orgId") and str(row.get("code") or "").isdigit():
            return {
                "symbol": code,
                "org_id": str(row["orgId"]),
                "name": str(row.get("zwjc") or ""),
                "market": str(row.get("category") or ""),
                "source": "cninfo.topSearch.fuzzy",
            }
    raise RuntimeError(f"cninfo topSearch 未找到 orgId: {code}")


def query_announcements_cninfo(
    symbol: str,
    *,
    org_id: str,
    days: int = 30,
    category: str | None = None,
    page_num: int = 1,
    page_size: int = 30,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    """POST hisAnnouncement/query → normalized items + raw total."""
    code = normalize_symbol(symbol)
    end_d = end or date.today()
    start_d = start or (end_d - timedelta(days=max(1, int(days))))
    se_date = f"{start_d.isoformat()}~{end_d.isoformat()}"
    column = cninfo_column(code)
    cat_param = resolve_category_param(category)
    form = {
        "pageNum": str(max(1, int(page_num))),
        "pageSize": str(min(30, max(1, int(page_size)))),
        "column": column,
        "tabName": "fulltext",
        "plate": "",
        "stock": f"{code},{org_id}",
        "searchkey": "",
        "secid": "",
        "category": cat_param,
        "trade": "",
        "seDate": se_date,
        "sortName": "",
        "sortType": "",
        "isHLtitle": "true",
    }
    with httpx.Client(timeout=20.0, headers=_HTTP_HEADERS, follow_redirects=True) as client:
        r = client.post(HIS_QUERY, data=form)
        r.raise_for_status()
        payload = r.json()
    raw = payload.get("announcements") or []
    items: list[dict[str, Any]] = []
    for a in raw:
        if not isinstance(a, dict):
            continue
        title = re.sub(r"<[^>]+>", "", str(a.get("announcementTitle") or "")).strip()
        adjunct = str(a.get("adjunctUrl") or "").lstrip("/")
        pdf = f"{STATIC_PDF}{adjunct}" if adjunct else None
        ann_id = str(a.get("announcementId") or "")
        published = _ms_to_iso(a.get("announcementTime"))
        cat = classify_title(title, a.get("announcementTypeName"))
        items.append(
            {
                "id": ann_id,
                "title": title,
                "published_at": published,
                "category": cat,
                "pdf_url": pdf,
                "adjunct_url": adjunct,
                "sec_name": str(a.get("secName") or ""),
                "symbol": code,
            }
        )
    return {
        "symbol": code,
        "org_id": org_id,
        "column": column,
        "se_date": se_date,
        "category": category,
        "total": int(payload.get("totalAnnouncement") or len(items)),
        "has_more": bool(payload.get("hasMore")),
        "items": items,
        "source": "cninfo.hisAnnouncement",
    }


def download_pdf_bytes(url: str) -> bytes:
    with httpx.Client(
        timeout=60.0,
        headers={**_HTTP_HEADERS, "Referer": CNINFO_BASE + "/"},
        follow_redirects=True,
    ) as client:
        r = client.get(url)
        r.raise_for_status()
        data = r.content
    if not data or len(data) < 100:
        raise RuntimeError("PDF 内容过短或为空")
    if not data[:5].startswith(b"%PDF"):
        # some cninfo return HTML error pages
        raise RuntimeError("响应不是 PDF（可能被拦截或链接失效）")
    return data


def fetch_sina_bulletins(symbol: str, *, days: int = 30, limit: int = 30) -> list[dict[str, Any]]:
    """Fallback: parse 新浪财经公司公告列表页（无 PDF 直链时给详情页）。"""
    code = normalize_symbol(symbol)
    url = "https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletin.php"
    with httpx.Client(timeout=15.0, headers={"User-Agent": _HTTP_HEADERS["User-Agent"]}, follow_redirects=True) as client:
        r = client.get(url, params={"stockid": code})
        r.raise_for_status()
        html = r.text
    # date ... detail href ... title
    pattern = re.compile(
        r"(\d{4}-\d{2}-\d{2}).{0,120}?href=\"(/corp/view/vCB_AllBulletinDetail\.php\?[^\"]+)\"[^>]*>([^<]+)",
        re.S,
    )
    cutoff = date.today() - timedelta(days=max(1, int(days)))
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pub, href, title in pattern.findall(html):
        title = re.sub(r"\s+", " ", title).strip()
        if not title or title in seen:
            continue
        try:
            pub_d = date.fromisoformat(pub)
        except ValueError:
            continue
        if pub_d < cutoff:
            continue
        seen.add(title)
        detail = "https://vip.stock.finance.sina.com.cn" + href
        items.append(
            {
                "id": f"sina:{code}:{pub}:{len(seen)}",
                "title": title,
                "published_at": pub,
                "category": classify_title(title),
                "pdf_url": None,
                "url": detail,
                "symbol": code,
            }
        )
        if len(items) >= limit:
            break
    return items
