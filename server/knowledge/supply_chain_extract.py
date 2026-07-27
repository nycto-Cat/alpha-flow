"""Supply-chain fact extraction: LLM JSON + evidence gate + conflict rules + Neo4j sync.

Evidence discipline: every fact MUST carry a non-empty evidence_text quote from source;
facts without quotes are discarded (anti-hallucination).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select

from server.market import instrument_registry as ireg
from server.market.symbol_sources import normalize_symbol
from server.storage.db import get_session_factory
from server.storage.models import Board, BoardMember, CompanySupplyChain, KnowledgeItem

logger = logging.getLogger(__name__)

QUALITY_RANK = {"official": 3, "company_qa": 2, "research_est": 1}
QUALITY_CONFIDENCE = {"official": 0.95, "company_qa": 0.85, "research_est": 0.6}
QUALITY_STATUS = {
    "official": "confirmed",
    "company_qa": "confirmed",
    "research_est": "pending",
}
QUALITY_LABEL_ZH = {
    "official": "法定披露",
    "company_qa": "互动易",
    "research_est": "研报估算",
}

# Collapse common short names so「阿里」/「阿里云」count as one counterparty.
_COUNTERPARTY_ALIASES = {
    "阿里": "阿里云",
    "阿里巴巴": "阿里云",
    "阿里巴巴集团": "阿里云",
    "字节": "字节跳动",
    "头条": "字节跳动",
    "抖音": "字节跳动",
    "腾讯控股": "腾讯",
    "腾讯公司": "腾讯",
}

_SECTION_HINTS = ("主要客户", "主要供应商", "前五大客户", "前五大供应商", "客户和供应商")
_DAILY_SYMBOL_CAP = 50
_EVIDENCE_SEP = "\n---\n"


def normalize_counterparty(name: str) -> str:
    """Canonical counterparty key for grouping / conflict (alias-aware)."""
    n = re.sub(r"\s+", "", str(name or "").strip())
    n = re.sub(r"(股份有限公司|有限责任公司|有限公司|集团股份|集团|控股)$", "", n)
    if not n:
        return ""
    return _COUNTERPARTY_ALIASES.get(n, n)


def preferred_counterparty_label(names: list[str]) -> str:
    """Pick a readable display name (prefer longer / aliased canonical)."""
    cleaned = [str(x).strip() for x in names if str(x).strip()]
    if not cleaned:
        return ""
    canon = normalize_counterparty(cleaned[0])
    # Prefer an original that equals canonical, else longest string.
    exact = [x for x in cleaned if normalize_counterparty(x) == canon and x == canon]
    if exact:
        return max(exact, key=len)
    same = [x for x in cleaned if normalize_counterparty(x) == canon]
    return max(same or cleaned, key=len)


def row_to_dict(row: CompanySupplyChain) -> dict[str, Any]:
    sym = row.symbol
    name = None
    try:
        name = ireg.stock_name(sym)
    except Exception:  # noqa: BLE001
        name = None
    return {
        "id": row.id,
        "symbol": sym,
        "name": name,
        "direction": row.direction,
        "counterparty": row.counterparty,
        "counterparty_symbol": row.counterparty_symbol,
        "relation_type": row.relation_type,
        "share_of_counterparty": row.share_of_counterparty,
        "share_of_revenue": row.share_of_revenue,
        "business_desc": row.business_desc,
        "period": row.period,
        "quality": row.quality,
        "quality_label": QUALITY_LABEL_ZH.get(row.quality, row.quality),
        "evidence_text": row.evidence_text,
        "source": row.source,
        "confidence": float(row.confidence),
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def normalize_fact(raw: dict[str, Any], *, symbol: str, default_quality: str) -> dict[str, Any] | None:
    """Whitelist + evidence gate. Returns None if evidence_text missing."""
    if not isinstance(raw, dict):
        return None
    evidence = str(raw.get("evidence_text") or "").strip()
    if not evidence:
        return None
    counterparty = str(raw.get("counterparty") or "").strip()
    if not counterparty:
        return None
    direction = str(raw.get("direction") or "").strip().lower()
    if direction not in ("supply", "consume"):
        # Heuristic: 供应商 of self → consume; 客户 of self → supply
        hint = str(raw.get("relation_type") or "") + str(raw.get("business_desc") or "")
        if "采购" in hint or "供应商" in hint:
            direction = "consume"
        else:
            direction = "supply"
    quality = str(raw.get("quality") or default_quality).strip().lower()
    if quality not in QUALITY_RANK:
        quality = default_quality if default_quality in QUALITY_RANK else "research_est"
    cp_sym = raw.get("counterparty_symbol")
    cp_sym_s = normalize_symbol(str(cp_sym)) if cp_sym else None
    if cp_sym_s and not re.fullmatch(r"\d{6}", cp_sym_s):
        cp_sym_s = None
    return {
        "symbol": normalize_symbol(symbol),
        "direction": direction,
        "counterparty": normalize_counterparty(counterparty)[:64] or counterparty[:64],
        "counterparty_symbol": cp_sym_s,
        "relation_type": str(raw.get("relation_type") or "")[:32],
        "share_of_counterparty": (str(raw.get("share_of_counterparty") or "")[:32] or None),
        "share_of_revenue": (str(raw.get("share_of_revenue") or "")[:32] or None),
        "business_desc": (str(raw.get("business_desc") or "")[:2000] or None),
        "period": (str(raw.get("period") or "")[:16] or None),
        "quality": quality,
        "evidence_text": evidence[:4000],
        "source": str(raw.get("source") or "")[:256],
        "confidence": float(QUALITY_CONFIDENCE.get(quality, 0.6)),
        "status": QUALITY_STATUS.get(quality, "pending"),
    }


def slice_customer_supplier_section(text: str, *, max_chars: int = 12000) -> str:
    """Locate 主要客户/供应商 section; fallback to head+tail of body."""
    body = (text or "").strip()
    if not body:
        return ""
    lower_idx = -1
    for hint in _SECTION_HINTS:
        i = body.find(hint)
        if i >= 0 and (lower_idx < 0 or i < lower_idx):
            lower_idx = i
    if lower_idx >= 0:
        chunk = body[max(0, lower_idx - 200) : lower_idx + max_chars]
        return chunk
    if len(body) <= max_chars:
        return body
    half = max_chars // 2
    return body[:half] + "\n…\n" + body[-half:]


async def collect_source_docs(symbol: str, *, news_days: int = 14) -> list[dict[str, Any]]:
    """Reuse knowledge_items (announcement PDF ingest + RSS) + 互动易 live fetch.

    Official disclosures (announcement/report) keep an 18-month lookback so年报/半年报
    「主要客户和供应商」sections remain available; news uses a short window.
    """
    sym = normalize_symbol(symbol)
    docs: list[dict[str, Any]] = []
    factory = get_session_factory()
    now = datetime.now(timezone.utc)
    news_cutoff = now - timedelta(days=max(14, news_days))
    official_cutoff = now - timedelta(days=550)  # ~18 months for annual/semi-annual
    async with factory() as db:
        rows = (
            await db.execute(
                select(KnowledgeItem)
                .where(
                    KnowledgeItem.status == "active",
                    KnowledgeItem.symbols.contains([sym]),
                    KnowledgeItem.ingested_at >= official_cutoff,
                )
                .order_by(KnowledgeItem.ingested_at.desc())
                .limit(120)
            )
        ).scalars().all()
        for r in rows:
            st = (r.source_type or "").lower()
            if st in ("announcement", "report"):
                quality = "official"
            elif st in ("news", "rss"):
                if r.ingested_at and r.ingested_at < news_cutoff:
                    continue
                quality = "research_est"
            elif st in ("company_qa", "irm"):
                quality = "company_qa"
            else:
                # session summaries / misc — skip (noise for supply-chain LLM)
                continue
            section = slice_customer_supplier_section(r.body or "")
            if not section.strip():
                continue
            if quality == "official":
                titled = r.title or ""
                body = r.body or ""
                looks_annual = any(k in titled for k in ("年报", "半年度", "年度报告", "半年报"))
                has_section = any(h in body for h in _SECTION_HINTS)
                if not looks_annual and not has_section and len(section) < 400:
                    continue
            docs.append(
                {
                    "title": r.title or "",
                    "text": section,
                    "source": r.source or f"knowledge:{r.id}",
                    "quality": quality,
                    "source_type": r.source_type,
                }
            )

    # 互动易 (best-effort)
    qa = await fetch_irm_qa_texts(sym, limit=12)
    for item in qa:
        docs.append(item)

    return docs[:24]


async def fetch_irm_qa_texts(symbol: str, *, limit: int = 12) -> list[dict[str, Any]]:
    """cninfo 互动易 search (free). Soft-fail to []."""
    import httpx

    sym = normalize_symbol(symbol)
    url = "https://irm.cninfo.com.cn/newircs/index/search"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; AlphaFlow/1.0)",
        "Referer": "https://irm.cninfo.com.cn/",
        "Content-Type": "application/json",
    }
    payload = {
        "pageNo": 1,
        "pageSize": max(1, min(int(limit), 20)),
        "searchTypes": ["11"],
        "keyWord": "",
        "marketCode": "",
        "stockCode": sym,
    }
    out: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=12.0, headers=headers, follow_redirects=True) as client:
            # Some deployments expect form POST; try JSON then form
            r = await client.post(url, json=payload)
            if r.status_code >= 400:
                r = await client.post(url, data=payload)
            if r.status_code >= 400:
                return []
            data = r.json()
    except Exception as exc:  # noqa: BLE001
        logger.info("irm qa fetch soft-fail %s: %s", sym, exc)
        return []

    rows = []
    if isinstance(data, dict):
        rows = data.get("data") or data.get("results") or data.get("list") or []
        if isinstance(rows, dict):
            rows = rows.get("results") or rows.get("list") or []
    if not isinstance(rows, list):
        return []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        q = str(row.get("question") or row.get("mainContent") or row.get("content") or "").strip()
        a = str(row.get("answer") or row.get("attachedContent") or row.get("pubContent") or "").strip()
        text = f"问：{q}\n答：{a}".strip()
        if len(text) < 20:
            continue
        out.append(
            {
                "title": f"互动易 {sym}",
                "text": text[:8000],
                "source": str(row.get("indexUrl") or row.get("url") or f"irm.cninfo:{sym}"),
                "quality": "company_qa",
                "source_type": "company_qa",
            }
        )
    return out


async def llm_extract_facts(
    *,
    symbol: str,
    doc: dict[str, Any],
) -> list[dict[str, Any]]:
    """Call LLM with strict JSON schema; discard items without evidence_text."""
    from server.core.model_provider import ModelProvider, ModelProviderError

    text = str(doc.get("text") or "")[:10000]
    if len(text) < 40:
        return []
    default_q = str(doc.get("quality") or "research_est")
    system = (
        "你是供应链事实抽取器。只从给定原文抽取本公司与客户/供应商关系。"
        "必须输出 JSON 对象：{\"facts\":[...]}。"
        "每条 fact 字段："
        "direction(supply=本公司供应给对方|consume=本公司向对方采购)、"
        "counterparty(对方名称)、counterparty_symbol(对方A股代码可空)、"
        "relation_type(封测代工|供货|代理|合资|技术协作|其他)、"
        "share_of_counterparty(占对方采购份额字符串可空)、"
        "share_of_revenue(占自身营收比例字符串可空)、"
        "business_desc(业务描述可空)、period(期间可空)、"
        "quality(official|company_qa|research_est)、"
        "evidence_text(必须是原文连续引句，禁止改写)、source。"
        "无原文依据的事实不要输出；evidence_text 为空的条目无效。"
        "不要 markdown。"
    )
    user = (
        f"本公司代码：{normalize_symbol(symbol)}\n"
        f"默认 quality：{default_q}\n"
        f"来源：{doc.get('source')}\n"
        f"标题：{doc.get('title')}\n"
        f"原文：\n{text}"
    )
    try:
        mp = ModelProvider()
        obj = await mp.complete_json(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.0,
            max_tokens=3000,
        )
    except (ModelProviderError, Exception) as exc:  # noqa: BLE001
        logger.warning("supply_chain LLM fail %s: %s", symbol, exc)
        return []

    facts_raw = obj.get("facts") if isinstance(obj, dict) else None
    if not isinstance(facts_raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in facts_raw:
        if isinstance(item, dict) and not item.get("source"):
            item = {**item, "source": doc.get("source") or ""}
        if isinstance(item, dict) and not item.get("quality"):
            item = {**item, "quality": default_q}
        norm = normalize_fact(item if isinstance(item, dict) else {}, symbol=symbol, default_quality=default_q)
        if norm:
            out.append(norm)
    return out


def conflict_key(fact: dict[str, Any]) -> tuple[str, str, str, str]:
    """Group by symbol + direction + canonical counterparty + relation."""
    return (
        str(fact.get("symbol") or ""),
        str(fact.get("direction") or ""),
        normalize_counterparty(str(fact.get("counterparty") or "")),
        str(fact.get("relation_type") or ""),
    )


def _evidence_chunks(text: str) -> list[str]:
    parts = [p.strip() for p in str(text or "").split(_EVIDENCE_SEP)]
    return [p for p in parts if p]


def _merge_evidence(existing: str, new: str) -> str | None:
    """Append new quote if not already present. None → no change needed."""
    new_e = (new or "").strip()
    if not new_e:
        return None
    chunks = _evidence_chunks(existing)
    if new_e in chunks:
        return None
    # Also skip if new is substring of an existing chunk (or vice versa heavily)
    for c in chunks:
        if new_e in c or c in new_e:
            return None
    chunks.append(new_e)
    merged = _EVIDENCE_SEP.join(chunks)
    return merged[:8000] if len(merged) > 8000 else merged


def decide_quality_conflict(
    new_quality: str,
    new_evidence: str,
    existing: list[tuple[str, str]],
) -> tuple[str, list[int]]:
    """Conflict rule for (symbol, direction, counterparty, relation_type).

    Returns (action, indices):
      - skip, [] — do nothing
      - merge, [peer_i] — append evidence into existing[peer_i]
      - insert, [supersede...] — insert new row; supersede listed indices
    """
    new_rank = QUALITY_RANK.get(str(new_quality), 0)
    to_supersede: list[int] = []
    same_rank_peers: list[int] = []
    new_e = (new_evidence or "").strip()
    for i, (old_quality, old_evidence) in enumerate(existing):
        old_rank = QUALITY_RANK.get(str(old_quality), 0)
        if old_rank > new_rank:
            return "skip", []
        if old_rank < new_rank:
            to_supersede.append(i)
            continue
        old_e = old_evidence or ""
        if new_e == old_e.strip() or (new_e and new_e in _evidence_chunks(old_e)):
            return "skip", []
        if new_e and any(new_e in c or c in new_e for c in _evidence_chunks(old_e)):
            return "skip", []
        same_rank_peers.append(i)
    if same_rank_peers:
        return "merge", [same_rank_peers[0]]
    return "insert", to_supersede


async def persist_facts(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Insert facts with quality conflict resolution; sync confirmed to Neo4j."""
    if not facts:
        return {"written": 0, "superseded": 0, "synced": 0, "merged": 0}
    factory = get_session_factory()
    written = 0
    superseded = 0
    merged = 0
    to_sync: list[CompanySupplyChain] = []
    async with factory() as db:
        for fact in facts:
            # Canonicalize counterparty before conflict lookup
            fact = {
                **fact,
                "counterparty": normalize_counterparty(str(fact.get("counterparty") or ""))[
                    :64
                ]
                or str(fact.get("counterparty") or "")[:64],
            }
            key = conflict_key(fact)
            existing = list(
                (
                    await db.execute(
                        select(CompanySupplyChain).where(
                            CompanySupplyChain.symbol == key[0],
                            CompanySupplyChain.direction == key[1],
                            CompanySupplyChain.counterparty == key[2],
                            CompanySupplyChain.relation_type == key[3],
                            CompanySupplyChain.status.in_(["pending", "confirmed"]),
                        )
                    )
                ).scalars().all()
            )
            # Also match legacy rows whose counterparty aliases to the same key
            if not existing:
                legacy = list(
                    (
                        await db.execute(
                            select(CompanySupplyChain).where(
                                CompanySupplyChain.symbol == key[0],
                                CompanySupplyChain.direction == key[1],
                                CompanySupplyChain.relation_type == key[3],
                                CompanySupplyChain.status.in_(["pending", "confirmed"]),
                            )
                        )
                    ).scalars().all()
                )
                existing = [
                    r for r in legacy if normalize_counterparty(r.counterparty) == key[2]
                ]
            action, idxs = decide_quality_conflict(
                str(fact["quality"]),
                str(fact["evidence_text"]),
                [(o.quality, o.evidence_text or "") for o in existing],
            )
            if action == "skip":
                continue
            if action == "merge":
                peer = existing[idxs[0]]
                merged_text = _merge_evidence(peer.evidence_text or "", str(fact["evidence_text"]))
                if merged_text:
                    peer.evidence_text = merged_text
                    peer.counterparty = key[2]  # canonicalize
                    if fact.get("share_of_counterparty") and not peer.share_of_counterparty:
                        peer.share_of_counterparty = fact["share_of_counterparty"]
                    if fact.get("share_of_revenue") and not peer.share_of_revenue:
                        peer.share_of_revenue = fact["share_of_revenue"]
                    if fact.get("source") and fact["source"] not in (peer.source or ""):
                        peer.source = ((peer.source or "") + " | " + fact["source"])[:256]
                    merged += 1
                continue
            for i in idxs:
                old = existing[i]
                if old.status != "superseded":
                    old.status = "superseded"
                    superseded += 1
            row = CompanySupplyChain(id=uuid4().hex, **fact)
            db.add(row)
            written += 1
            if row.status == "confirmed":
                to_sync.append(row)
        await db.commit()
        for row in to_sync:
            await db.refresh(row)

    synced = 0
    for row in to_sync:
        try:
            sync_fact_to_neo4j(row)
            synced += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("neo4j supply sync fail %s: %s", row.id, exc)
    return {"written": written, "superseded": superseded, "synced": synced, "merged": merged}


def sync_fact_to_neo4j(row: CompanySupplyChain) -> None:
    """Write SUPPLIES_TO edge; ExternalCo for unlisted counterparties."""
    from server.memory import graph as kg

    self_name = f"公司_{normalize_symbol(row.symbol)}"
    kg.merge_node("Company", self_name, {"symbol": normalize_symbol(row.symbol)})

    cp_sym = row.counterparty_symbol
    if cp_sym and re.fullmatch(r"\d{6}", str(cp_sym)):
        other_label, other_name = "Company", f"公司_{cp_sym}"
        kg.merge_node(other_label, other_name, {"symbol": cp_sym, "display_name": row.counterparty})
    else:
        other_label, other_name = "ExternalCo", str(row.counterparty)
        kg.merge_node(other_label, other_name, {"display_name": row.counterparty})

    props = {
        "share": row.share_of_counterparty or "",
        "share_of_revenue": row.share_of_revenue or "",
        "relation_type": row.relation_type or "",
        "period": row.period or "",
        "quality": row.quality,
        "fact_id": row.id,
        "direction": row.direction,
    }
    if row.direction == "supply":
        kg.merge_rel("Company", self_name, "SUPPLIES_TO", other_label, other_name, props)
    else:
        # consume: counterparty supplies to us
        kg.merge_rel(other_label, other_name, "SUPPLIES_TO", "Company", self_name, props)


async def extract_symbol(symbol: str) -> dict[str, Any]:
    sym = normalize_symbol(symbol)
    docs = await collect_source_docs(sym)
    all_facts: list[dict[str, Any]] = []
    discarded_no_evidence = 0
    for doc in docs:
        facts = await llm_extract_facts(symbol=sym, doc=doc)
        all_facts.extend(facts)
    # Count would-be discards is inside normalize; track via re-parse not needed
    persist = await persist_facts(all_facts)
    return {
        "symbol": sym,
        "docs": len(docs),
        "facts_extracted": len(all_facts),
        "discarded_no_evidence_policy": "enforced_in_normalize_fact",
        **persist,
    }


async def resolve_universe(*, limit: int = _DAILY_SYMBOL_CAP) -> list[str]:
    """Watchlist + positions + hot board constituents, capped."""
    from server.knowledge.connectors.announcement import watchlist_and_position_symbols

    symbols = list(await watchlist_and_position_symbols())
    factory = get_session_factory()
    async with factory() as db:
        boards = (
            await db.execute(
                select(Board).where(Board.type.in_(["concept", "style"])).limit(8)
            )
        ).scalars().all()
        board_ids = [b.id for b in boards]
        if board_ids:
            mems = (
                await db.execute(
                    select(BoardMember.symbol)
                    .where(BoardMember.board_id.in_(board_ids))
                    .limit(200)
                )
            ).scalars().all()
            symbols.extend(mems)
    out: list[str] = []
    seen: set[str] = set()
    for s in symbols:
        code = normalize_symbol(s)
        if not re.fullmatch(r"\d{6}", code) or code in seen:
            continue
        seen.add(code)
        out.append(code)
        if len(out) >= limit:
            break
    return out


async def run_supply_chain_job(*, limit: int = _DAILY_SYMBOL_CAP) -> dict[str, Any]:
    symbols = await resolve_universe(limit=limit)
    results: list[dict[str, Any]] = []
    written = 0
    for sym in symbols:
        try:
            res = await extract_symbol(sym)
            results.append(res)
            written += int(res.get("written") or 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("supply_chain job fail %s: %s", sym, exc)
            results.append({"symbol": sym, "error": str(exc)})
    return {
        "universe": len(symbols),
        "symbols": symbols,
        "written": written,
        "results": results[:20],
    }


async def list_facts(
    *,
    symbol: str | None = None,
    direction: str = "both",
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(CompanySupplyChain).where(
            CompanySupplyChain.status.notin_(["superseded", "rejected"])
        )
        if symbol:
            q = q.where(CompanySupplyChain.symbol == normalize_symbol(symbol))
        if status:
            q = q.where(CompanySupplyChain.status == status)
        if direction in ("supply", "consume"):
            q = q.where(CompanySupplyChain.direction == direction)
        q = q.order_by(CompanySupplyChain.updated_at.desc()).limit(min(max(limit, 1), 500))
        rows = (await db.execute(q)).scalars().all()
        return [row_to_dict(r) for r in rows]


async def list_pending(*, limit: int = 100) -> list[dict[str, Any]]:
    return await list_facts(status="pending", limit=limit)


async def list_pending_groups(*, limit: int = 100) -> dict[str, Any]:
    """Pending facts grouped by (symbol, direction, canonical counterparty).

    One confirmation unit = one counterparty relationship; multiple quotes are evidences.
    """
    # Fetch a wider flat set then group (aliases may split rows historically)
    flat = await list_facts(status="pending", limit=min(max(limit * 5, 100), 500))
    groups_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for it in flat:
        sym = str(it.get("symbol") or "")
        direction = str(it.get("direction") or "")
        cp_key = normalize_counterparty(str(it.get("counterparty") or ""))
        key = (sym, direction, cp_key)
        ev_chunks = _evidence_chunks(str(it.get("evidence_text") or ""))
        evidences = [
            {
                "fact_id": it["id"],
                "evidence_text": chunk,
                "source": it.get("source") or "",
                "period": it.get("period"),
            }
            for chunk in (ev_chunks or [str(it.get("evidence_text") or "")])
        ]
        if key not in groups_map:
            groups_map[key] = {
                "group_id": f"{sym}:{direction}:{cp_key}",
                "symbol": sym,
                "name": it.get("name"),
                "direction": direction,
                "counterparty": preferred_counterparty_label(
                    [str(it.get("counterparty") or ""), cp_key]
                ),
                "counterparty_symbol": it.get("counterparty_symbol"),
                "relation_type": it.get("relation_type") or "",
                "share_of_counterparty": it.get("share_of_counterparty"),
                "share_of_revenue": it.get("share_of_revenue"),
                "business_desc": it.get("business_desc"),
                "period": it.get("period"),
                "quality": it.get("quality"),
                "quality_label": it.get("quality_label"),
                "confidence": it.get("confidence"),
                "fact_ids": [it["id"]],
                "evidences": evidences,
                "counterparty_variants": [str(it.get("counterparty") or "")],
            }
        else:
            g = groups_map[key]
            g["fact_ids"].append(it["id"])
            g["counterparty_variants"].append(str(it.get("counterparty") or ""))
            g["counterparty"] = preferred_counterparty_label(g["counterparty_variants"])
            # Dedup evidence texts
            seen = {e["evidence_text"] for e in g["evidences"]}
            for e in evidences:
                if e["evidence_text"] not in seen:
                    g["evidences"].append(e)
                    seen.add(e["evidence_text"])
            if not g.get("share_of_counterparty") and it.get("share_of_counterparty"):
                g["share_of_counterparty"] = it["share_of_counterparty"]
            if not g.get("share_of_revenue") and it.get("share_of_revenue"):
                g["share_of_revenue"] = it["share_of_revenue"]

    groups = list(groups_map.values())[:limit]

    # Coverage hint: how many symbols have any facts vs pending-only
    factory = get_session_factory()
    async with factory() as db:
        n_sym_all = (
            await db.execute(
                select(func.count(func.distinct(CompanySupplyChain.symbol))).where(
                    CompanySupplyChain.status.in_(["pending", "confirmed"])
                )
            )
        ).scalar() or 0
        n_pending_facts = (
            await db.execute(
                select(func.count()).where(CompanySupplyChain.status == "pending")
            )
        ).scalar() or 0
        n_confirmed = (
            await db.execute(
                select(func.count()).where(CompanySupplyChain.status == "confirmed")
            )
        ).scalar() or 0

    return {
        "groups": groups,
        "count": len(groups),
        "meta": {
            "pending_groups": len(groups),
            "pending_facts": int(n_pending_facts),
            "confirmed_facts": int(n_confirmed),
            "symbols_with_facts": int(n_sym_all),
            "note": (
                "仅「研报估算」(research_est) 需人工确认；"
                "法定披露 / 互动易写入后自动确认。"
                f"库内已有 {int(n_sym_all)} 只股票的供应链事实，"
                f"其中待确认 {len(groups)} 组（{int(n_pending_facts)} 条原始行）。"
                "抽取范围：自选 + 持仓 + 热门板块成分（每日任务上限约 50 只）。"
            ),
        },
    }


async def set_fact_status(fact_id: str, status: str) -> dict[str, Any] | None:
    if status not in ("confirmed", "rejected", "pending"):
        raise ValueError("invalid status")
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(CompanySupplyChain, fact_id)
        if row is None:
            return None
        row.status = status
        await db.commit()
        await db.refresh(row)
        if status == "confirmed":
            try:
                sync_fact_to_neo4j(row)
            except Exception as exc:  # noqa: BLE001
                logger.warning("neo4j sync on confirm fail: %s", exc)
        return row_to_dict(row)


async def set_group_status(fact_ids: list[str], status: str) -> dict[str, Any]:
    """Confirm/reject a counterparty group: one Neo4j edge, merge evidences onto primary."""
    if status not in ("confirmed", "rejected"):
        raise ValueError("invalid status")
    ids = [str(x) for x in fact_ids if x]
    if not ids:
        raise ValueError("fact_ids required")
    factory = get_session_factory()
    primary: CompanySupplyChain | None = None
    updated = 0
    async with factory() as db:
        rows = list(
            (
                await db.execute(
                    select(CompanySupplyChain).where(CompanySupplyChain.id.in_(ids))
                )
            ).scalars().all()
        )
        if not rows:
            return {"ok": False, "updated": 0, "error": "no facts found"}
        # Prefer longest evidence as primary
        rows.sort(key=lambda r: len(r.evidence_text or ""), reverse=True)
        primary = rows[0]
        all_chunks: list[str] = []
        sources: list[str] = []
        for r in rows:
            for c in _evidence_chunks(r.evidence_text or ""):
                if c not in all_chunks:
                    all_chunks.append(c)
            if r.source and r.source not in sources:
                sources.append(r.source)
            if r.share_of_counterparty and not primary.share_of_counterparty:
                primary.share_of_counterparty = r.share_of_counterparty
            if r.share_of_revenue and not primary.share_of_revenue:
                primary.share_of_revenue = r.share_of_revenue
        primary.counterparty = normalize_counterparty(primary.counterparty) or primary.counterparty
        primary.evidence_text = _EVIDENCE_SEP.join(all_chunks)[:8000]
        primary.source = " | ".join(sources)[:256]
        primary.status = status
        updated += 1
        for r in rows[1:]:
            r.status = "superseded" if status == "confirmed" else status
            updated += 1
        await db.commit()
        await db.refresh(primary)

    if status == "confirmed" and primary is not None:
        try:
            sync_fact_to_neo4j(primary)
        except Exception as exc:  # noqa: BLE001
            logger.warning("neo4j sync on group confirm fail: %s", exc)

    return {
        "ok": True,
        "updated": updated,
        "primary_id": primary.id if primary else None,
        "status": status,
        "evidences": len(_evidence_chunks(primary.evidence_text or "")) if primary else 0,
    }
