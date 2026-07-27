"""Analysis cards → PostgreSQL + Milvus + Neo4j."""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence
from uuid import uuid4

from sqlalchemy import or_, select

from server.config import get_settings
from server.core.embedding import EmbeddingProvider
from server.market.symbol_sources import normalize_symbol
from server.memory import card_review as rev
from server.memory import graph as kg
from server.research.composite import spearman_ic
from server.research.prediction_stats import prediction_growth_for_role
from server.storage.db import get_session_factory
from server.storage.milvus import upsert_vectors
from server.storage.models import AnalysisCard, Factor, RoleGrowth, StockDaily

logger = logging.getLogger(__name__)

# Read-only factor consumption tools (must match plugin.factor_toolkit.*)
FACTOR_CONSUME_TOOLS: frozenset[str] = frozenset(
    {
        "list_valid_factors",
        "rank_stocks_by_factor",
        "rank_by_composite",
    }
)

_EVIDENCE_BRACKET_RE = re.compile(r"^\[([^,\]]+)(?:,[^\]]*)?\]\s*(.*)$", re.DOTALL)


def _expires_at() -> datetime:
    days = get_settings().card_expire_days or 5
    return datetime.now(timezone.utc) + timedelta(days=days)


def normalize_evidence(evidence: list[Any], tool_fallback: list[dict[str, Any]] | None = None) -> list[str]:
    """Ensure every evidence line carries [source, data_asof]."""
    out: list[str] = []
    for e in evidence or []:
        if isinstance(e, str):
            if "[" in e and "]" in e:
                out.append(e)
            else:
                out.append(f"[unknown, {datetime.now(timezone.utc).date().isoformat()}] {e}")
        elif isinstance(e, dict):
            src = e.get("source") or "unknown"
            asof = e.get("data_asof") or datetime.now(timezone.utc).isoformat()
            text = e.get("text") or e.get("summary") or str(e)
            out.append(f"[{src}, {asof}] {text}")
    if not out and tool_fallback:
        for t in tool_fallback:
            out.append(
                f"[{t.get('source')}, {t.get('data_asof')}] {t.get('summary') or ''}"
            )
    return out


def _parse_evidence_line(line: str) -> tuple[str, str]:
    """Return (source, body_text) from a normalized evidence line."""
    raw = str(line or "").strip()
    m = _EVIDENCE_BRACKET_RE.match(raw)
    if not m:
        return "", raw
    return m.group(1).strip(), (m.group(2) or "").strip()


def extract_factor_tools_from_evidence(evidence: Sequence[Any]) -> list[str]:
    """Detect factor consumption tool names from evidence source strings."""
    found: list[str] = []
    seen: set[str] = set()
    for e in evidence or []:
        line = e if isinstance(e, str) else str(e)
        source, body = _parse_evidence_line(line)
        hay = f"{source} {body}"
        for tool in FACTOR_CONSUME_TOOLS:
            if tool in seen:
                continue
            if (
                f"plugin.factor_toolkit.{tool}" in hay
                or source.endswith(f".{tool}")
                or source == tool
            ):
                seen.add(tool)
                found.append(tool)
    return found


def _factor_name_in_text(name: str, text: str) -> bool:
    """Conservative name match — prefer miss over false positive."""
    n = (name or "").strip()
    if len(n) < 2 or not text:
        return False
    if n not in text:
        return False
    if re.fullmatch(r"[A-Za-z0-9_.\-]+", n):
        return (
            re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", text) is not None
        )
    return True


def extract_factor_refs_from_evidence(
    evidence: Sequence[Any],
    factor_names: Sequence[str],
) -> list[str]:
    """Match known factor names appearing in evidence text (longest-first)."""
    names = sorted(
        {str(n).strip() for n in factor_names if n and str(n).strip()},
        key=len,
        reverse=True,
    )
    if not names:
        return []
    blob_parts: list[str] = []
    for e in evidence or []:
        line = e if isinstance(e, str) else str(e)
        _src, body = _parse_evidence_line(line)
        blob_parts.append(body or line)
    blob = "\n".join(blob_parts)
    hits: list[str] = []
    remaining = blob
    for name in names:
        if _factor_name_in_text(name, remaining):
            hits.append(name)
            remaining = remaining.replace(name, " " * len(name))
    return hits


def merge_factor_consumption_meta(
    meta: dict[str, Any] | None,
    evidence: Sequence[Any],
    *,
    factor_names: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Return meta copy with factor_tools / factor_refs when detected; else unchanged keys."""
    out = dict(meta or {})
    tools = extract_factor_tools_from_evidence(evidence)
    if tools:
        out["factor_tools"] = tools
        refs = extract_factor_refs_from_evidence(evidence, list(factor_names or []))
        if refs:
            out["factor_refs"] = refs
    return out


async def save_card(card: dict[str, Any], *, session_id: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    if not settings.memory_cards:
        return card

    cid = str(card.get("id") or uuid4().hex)
    evidence = normalize_evidence(list(card.get("evidence") or []))
    symbol = card.get("symbol")
    title = str(card.get("title") or f"{symbol or '研究'} 分析卡片")
    view = str(card.get("view") or "关注")
    confidence = float(card.get("confidence") or 0.6)
    created_by = str(card.get("created_by") or "strategy_manager")
    created_at = datetime.now(timezone.utc)
    if card.get("created_at"):
        try:
            created_at = datetime.fromisoformat(str(card["created_at"]).replace("Z", "+00:00"))
        except ValueError:
            pass
    expires = _expires_at()
    if card.get("expires_at"):
        try:
            expires = datetime.fromisoformat(str(card["expires_at"]).replace("Z", "+00:00"))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    milvus_id = f"card:{cid}"

    meta = dict(card.get("meta") or {})
    factory = get_session_factory()
    async with factory() as db:
        factor_names: list[str] = []
        if extract_factor_tools_from_evidence(evidence):
            try:
                factor_names = list(
                    (await db.execute(select(Factor.name))).scalars().all()
                )
            except Exception:  # noqa: BLE001
                logger.warning("save_card: failed to load factor names for refs", exc_info=True)
                factor_names = []
        meta = merge_factor_consumption_meta(meta, evidence, factor_names=factor_names)

        row = AnalysisCard(
            id=cid,
            symbol=symbol,
            title=title,
            view=view,
            evidence=evidence,
            confidence=confidence,
            created_by=created_by,
            created_at=created_at,
            expires_at=expires,
            review_result=None,
            milvus_id=milvus_id,
            session_id=session_id,
            meta=meta,
        )
        db.add(row)
        # growth counter
        growth = await db.get(RoleGrowth, created_by)
        if growth is None:
            growth = RoleGrowth(role_id=created_by, cards_total=1, cards_hit=0, hit_rate=0.0)
            db.add(growth)
        else:
            growth.cards_total = int(growth.cards_total or 0) + 1
            growth.hit_rate = (
                float(growth.cards_hit or 0) / growth.cards_total if growth.cards_total else 0.0
            )
        await db.commit()

    # vector
    blob = f"{title}\n{view}\n" + "\n".join(evidence)
    emb = await EmbeddingProvider(settings).embed_one(blob)
    upsert_vectors(
        [
            {
                "id": milvus_id,
                "embedding": emb,
                "text": blob[:8000],
                "source": f"analysis_card:{created_by}",
                "data_asof": created_at.isoformat(),
                "symbols": symbol or "",
                "meta_json": json.dumps(
                    {"kind": "card", "card_id": cid, "view": view}, ensure_ascii=False
                ),
            }
        ],
        settings=settings,
    )

    # graph
    if symbol:
        kg.merge_node("Company", f"公司_{symbol}", {"symbol": symbol})
        kg.merge_node("Event", title[:80], {"card_id": cid})
        kg.merge_rel("Company", f"公司_{symbol}", "MENTIONED_IN", "Event", title[:80])

    # also ingest as knowledge item
    from server.knowledge.ingest import ingest_document

    await ingest_document(
        title=title,
        body=blob,
        source=f"analysis_card:{cid}",
        source_type="card",
        data_asof=created_at,
        symbols=[symbol] if symbol else [],
        meta={"card_id": cid, "view": view},
    )

    return {
        "id": cid,
        "symbol": symbol,
        "title": title,
        "view": view,
        "evidence": evidence,
        "confidence": confidence,
        "created_by": created_by,
        "created_at": created_at.isoformat(),
        "expires_at": expires.isoformat(),
        "review_result": None,
        "milvus_id": milvus_id,
        "session_id": session_id,
        "meta": meta,
    }


async def list_cards(
    *,
    symbol: str | None = None,
    id_prefix: str | None = None,
    q: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    from sqlalchemy import func

    factory = get_session_factory()
    lim = min(max(int(limit or 20), 1), 200)
    off = max(int(offset or 0), 0)
    async with factory() as db:
        filters = []
        if symbol:
            filters.append(AnalysisCard.symbol == symbol.strip().upper())
        if id_prefix:
            pref = id_prefix.strip().lower()
            if pref:
                filters.append(AnalysisCard.id.like(f"{pref}%"))
        if q:
            term = q.strip()
            if term:
                like = f"%{term}%"
                filters.append(
                    or_(
                        AnalysisCard.title.ilike(like),
                        AnalysisCard.symbol.ilike(like),
                        AnalysisCard.view.ilike(like),
                        AnalysisCard.id.ilike(f"{term.lower()}%"),
                    )
                )
        count_q = select(func.count()).select_from(AnalysisCard)
        stmt = select(AnalysisCard).order_by(AnalysisCard.created_at.desc())
        for f in filters:
            count_q = count_q.where(f)
            stmt = stmt.where(f)
        total = int((await db.execute(count_q)).scalar() or 0)
        rows = (await db.execute(stmt.offset(off).limit(lim))).scalars().all()
        items = [_enrich_card_dict(_card_dict(r)) for r in rows]
        return {"items": items, "count": len(items), "total": total, "limit": lim, "offset": off}


async def get_card(card_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(AnalysisCard, card_id)
        return _enrich_card_dict(_card_dict(row)) if row else None


async def search_cards_by_symbol(symbol: str, *, limit: int = 10) -> list[dict[str, Any]]:
    data = await list_cards(symbol=symbol, limit=limit)
    return list(data.get("items") or [])


def _resolve_stock_name(symbol: str | None, meta: dict[str, Any]) -> str | None:
    """Prefer meta.name, then instrument registry."""
    raw = meta.get("name")
    if raw and str(raw).strip():
        return str(raw).strip()
    code = normalize_symbol(symbol or "")
    if not code:
        return None
    try:
        from server.market import instrument_registry as ireg

        return ireg.stock_name(code)
    except Exception:  # noqa: BLE001
        logger.debug("stock name lookup failed for %s", code, exc_info=True)
        return None


def _t1_book_size(meta: dict[str, Any]) -> int:
    if meta.get("book_size") is not None:
        try:
            return max(1, int(meta["book_size"]))
        except (TypeError, ValueError):
            pass
    # Legacy cards: long book default 20, short 10 (composite TOP_LONG/TOP_SHORT)
    return 10 if str(meta.get("side") or "") == "short" else 20


def _confidence_note_for(meta: dict[str, Any], confidence: float) -> str:
    """Human-readable confidence explanation; regenerate T+1 when meta allows."""
    stored = meta.get("confidence_note")
    kind = str(meta.get("kind") or "")
    if kind == "t1_prediction" and meta.get("score") is not None:
        try:
            from server.research.composite import prediction_confidence

            _conf, note = prediction_confidence(
                score=float(meta["score"]),
                rank=int(meta.get("rank") or 1),
                book_size=_t1_book_size(meta),
                mean_abs_icir=(
                    float(meta["mean_abs_icir"])
                    if meta.get("mean_abs_icir") is not None
                    else None
                ),
            )
            return note
        except Exception:  # noqa: BLE001
            logger.debug("prediction confidence note failed", exc_info=True)
    if stored and str(stored).strip():
        return str(stored).strip()
    if kind == "flow_divergence":
        label = meta.get("caliber_label") or (
            "真实源" if meta.get("caliber") == "real_main" else "量能估算"
        )
        if meta.get("caliber") == "real_main":
            return f"背离信号·{label}口径：证据较硬，默认置信度 {confidence:.2f}"
        return f"背离信号·{label}口径：量能结构估算（非主力事实），默认置信度 {confidence:.2f}"
    return f"角色产出默认置信度 {confidence:.2f}（未单独标定证据强度）"


def _maybe_refresh_t1_confidence(meta: dict[str, Any], confidence: float) -> float:
    """Recompute saturated legacy T+1 confidences (all ~0.85) from meta when possible."""
    if str(meta.get("kind") or "") != "t1_prediction" or meta.get("score") is None:
        return confidence
    try:
        from server.research.composite import prediction_confidence

        conf, _note = prediction_confidence(
            score=float(meta["score"]),
            rank=int(meta.get("rank") or 1),
            book_size=_t1_book_size(meta),
            mean_abs_icir=(
                float(meta["mean_abs_icir"]) if meta.get("mean_abs_icir") is not None else None
            ),
        )
        return conf
    except Exception:  # noqa: BLE001
        return confidence


def _enrich_card_dict(card: dict[str, Any]) -> dict[str, Any]:
    meta = dict(card.get("meta") or {})
    conf = float(card.get("confidence") or 0.0)
    conf = _maybe_refresh_t1_confidence(meta, conf)
    name = _resolve_stock_name(card.get("symbol"), meta)
    note = _confidence_note_for(meta, conf)
    if name and not meta.get("name"):
        meta["name"] = name
    if note and not meta.get("confidence_note"):
        meta["confidence_note"] = note
    card["name"] = name
    card["confidence"] = conf
    card["confidence_note"] = note
    card["meta"] = meta
    return card


def _card_dict(r: AnalysisCard) -> dict[str, Any]:
    hit = None
    rr = r.review_result if isinstance(r.review_result, dict) else None
    if rr:
        hit = rr.get("hit")
    meta = dict(r.meta or {})
    demo = bool(meta.get("demo_polluted")) or rev.is_demo_polluted(list(r.evidence or []))
    return {
        "id": r.id,
        "symbol": r.symbol,
        "title": r.title,
        "view": r.view,
        "evidence": r.evidence,
        "confidence": r.confidence,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        "review_result": rr,
        "hit": hit,
        "verdict": (rr or {}).get("verdict"),
        "demo_polluted": demo,
        "meta": meta,
        "session_id": r.session_id,
    }


async def _eod_close(db: Any, symbol: str, on_or_before: date) -> tuple[date | None, float | None]:
    """Last stock_daily.close on or before date — never live quote."""
    code = normalize_symbol(symbol)
    if not code:
        return None, None
    row = (
        await db.execute(
            select(StockDaily)
            .where(
                StockDaily.symbol == code,
                StockDaily.trade_date <= on_or_before,
                StockDaily.close.is_not(None),
            )
            .order_by(StockDaily.trade_date.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.close is None:
        return None, None
    return row.trade_date, float(row.close)


async def scan_demo_pollution() -> dict[str, Any]:
    """Mark cards whose evidence cites alphaflow.demo.* as demo_polluted=true."""
    factory = get_session_factory()
    marked = 0
    already = 0
    clean = 0
    async with factory() as db:
        rows = (await db.execute(select(AnalysisCard))).scalars().all()
        for card in rows:
            polluted = rev.is_demo_polluted(list(card.evidence or []))
            meta = dict(card.meta or {})
            if polluted:
                if meta.get("demo_polluted"):
                    already += 1
                else:
                    meta["demo_polluted"] = True
                    meta["demo_isolated_at"] = datetime.now(timezone.utc).isoformat()
                    card.meta = meta
                    marked += 1
            else:
                if meta.pop("demo_polluted", None) is not None:
                    meta.pop("demo_isolated_at", None)
                    card.meta = meta
                clean += 1
        await db.commit()
    return {
        "ok": True,
        "marked": marked,
        "already_marked": already,
        "clean": clean,
        "total": marked + already + clean,
    }


async def clear_demo_polluted_cards() -> dict[str, Any]:
    """Delete demo-polluted cards (and their review_result) then recompute growth."""
    factory = get_session_factory()
    deleted_ids: list[str] = []
    async with factory() as db:
        rows = (await db.execute(select(AnalysisCard))).scalars().all()
        for card in rows:
            meta = dict(card.meta or {})
            if meta.get("demo_polluted") or rev.is_demo_polluted(list(card.evidence or [])):
                deleted_ids.append(card.id)
                await db.delete(card)
        await db.commit()
    growth = await recompute_growth()
    return {"ok": True, "deleted": len(deleted_ids), "ids": deleted_ids[:50], "growth": growth}


async def recompute_growth() -> list[dict[str, Any]]:
    """Rebuild RoleGrowth from non-demo cards with definitive hit True/False."""
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(AnalysisCard))).scalars().all()
        stats: dict[str, dict[str, int]] = {}
        demo_by_role: dict[str, int] = {}
        for card in rows:
            role = card.created_by or "unknown"
            meta = dict(card.meta or {})
            if meta.get("demo_polluted") or rev.is_demo_polluted(list(card.evidence or [])):
                demo_by_role[role] = demo_by_role.get(role, 0) + 1
                continue
            # T+1 predictions are scored on the separate「预测」dimension
            if meta.get("kind") == "t1_prediction":
                continue
            bucket = stats.setdefault(role, {"total": 0, "reviewed": 0, "hit": 0, "neutral": 0, "pending": 0})
            bucket["total"] += 1
            rr = card.review_result if isinstance(card.review_result, dict) else None
            if not rr:
                bucket["pending"] += 1
                continue
            hit = rr.get("hit")
            if hit is True:
                bucket["reviewed"] += 1
                bucket["hit"] += 1
            elif hit is False:
                bucket["reviewed"] += 1
            else:
                bucket["neutral"] += 1

        existing = (await db.execute(select(RoleGrowth))).scalars().all()
        by_id = {g.role_id: g for g in existing}
        role_ids = set(stats) | set(demo_by_role) | set(by_id)
        out: list[dict[str, Any]] = []
        for role_id in sorted(role_ids):
            st = stats.get(
                role_id, {"total": 0, "reviewed": 0, "hit": 0, "neutral": 0, "pending": 0}
            )
            reviewed = st["reviewed"]  # 可判定 = hit True/False
            hits = st["hit"]
            neutral = st["neutral"]
            pending = st["pending"]
            checked = reviewed + neutral  # 已回检
            rate = (hits / reviewed) if reviewed else 0.0
            demo_n = demo_by_role.get(role_id, 0)
            # total = 可判定 + 中性 + 未到期
            report = (
                f"真实卡片 {st['total']}（已回检 {checked}：可判定 {reviewed} + "
                f"中性 {neutral} · 命中 {hits}"
            )
            if pending:
                report += f"｜未到期 {pending}"
            report += "）｜另有隔离演示卡 "
            report += f"{demo_n} 张、预测卡走预测维度"
            growth = by_id.get(role_id)
            if growth is None:
                growth = RoleGrowth(
                    role_id=role_id,
                    cards_total=st["total"],
                    cards_hit=hits,
                    hit_rate=rate,
                    report=report,
                )
                db.add(growth)
            else:
                growth.cards_total = st["total"]
                growth.cards_hit = hits
                growth.hit_rate = rate
                growth.report = report
            out.append(
                {
                    "role_id": role_id,
                    "cards_total": st["total"],
                    "cards_hit": hits,
                    "cards_reviewed": reviewed,
                    "cards_neutral_unverified": neutral,
                    "cards_pending": pending,
                    "cards_checked": checked,
                    "hit_rate": rate,
                    "demo_isolated": demo_n,
                    "report": report,
                }
            )
        await db.commit()
        return out


async def review_due_cards(
    *,
    review_again: bool = False,
    limit: int = 500,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Review expired (or all if review_again) non-demo cards using stock_daily EOD closes."""
    now = as_of or datetime.now(timezone.utc)
    factory = get_session_factory()
    reviewed = 0
    skipped_demo = 0
    skipped_price = 0
    skipped_not_due = 0
    results: list[dict[str, Any]] = []

    async with factory() as db:
        rows = (
            await db.execute(select(AnalysisCard).order_by(AnalysisCard.expires_at.asc()).limit(limit))
        ).scalars().all()
        for card in rows:
            meta = dict(card.meta or {})
            if meta.get("demo_polluted") or rev.is_demo_polluted(list(card.evidence or [])):
                if not meta.get("demo_polluted"):
                    meta["demo_polluted"] = True
                    meta["demo_isolated_at"] = now.isoformat()
                    card.meta = meta
                skipped_demo += 1
                continue

            due = card.expires_at
            if due and due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            prev_rr = card.review_result if isinstance(card.review_result, dict) else None
            # no_price: always eligible for retry once stock_daily is backfilled
            is_no_price = bool(prev_rr and str(prev_rr.get("verdict") or "") == "no_price")
            if review_again:
                # Force re-check all non-demo cards (rewrite stubs / refresh growth)
                pass
            else:
                if prev_rr is not None and not is_no_price:
                    continue
                if not is_no_price and due and due > now:
                    skipped_not_due += 1
                    continue

            created = card.created_at or now
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            create_d = created.date()
            # T+1 prediction cards: baseline = prediction_date close, review = target_date close
            is_t1 = meta.get("kind") == "t1_prediction" or int(meta.get("horizon") or 0) == 1
            if is_t1:
                pred_d = rev.to_date(meta.get("prediction_date")) or create_d
                tgt_d = rev.to_date(meta.get("target_date")) or (due.date() if due else now.date())
                # Not due until target day has passed (have EOD); no_price retries bypass
                if (
                    not review_again
                    and not is_no_price
                    and tgt_d >= now.date()
                    and (due is None or due > now)
                ):
                    # still allow if expires passed
                    if due and due > now:
                        skipped_not_due += 1
                        continue
                create_d = pred_d
                due_d = tgt_d
            else:
                # Align to trading calendar via stock_daily on_or_before; never use live quotes.
                if due and due.date() <= now.date():
                    due_d = due.date()
                elif review_again:
                    due_d = now.date()
                else:
                    due_d = (due or now).date()

            evidence_px = None if is_t1 else rev.extract_evidence_price(list(card.evidence or []))
            baseline_source = "evidence"
            baseline_date = create_d
            baseline_price = evidence_px
            if baseline_price is None:
                bd, bp = await _eod_close(db, str(card.symbol or ""), create_d)
                if bd is None or bp is None:
                    card.review_result = {
                        "hit": None,
                        "verdict": "no_price",
                        "reason": f"无法取得基准价（evidence 无成交价且 stock_daily 无 {create_d} 及之前收盘）",
                        "baseline_date": create_d.isoformat(),
                        "review_date": due_d.isoformat(),
                        "reviewed_at": now.isoformat(),
                        "note": "无基准价，跳过命中判定",
                        "horizon": 1 if is_t1 else None,
                    }
                    skipped_price += 1
                    continue
                baseline_date, baseline_price = bd, bp
                baseline_source = "stock_daily.close"

            rd, rp = await _eod_close(db, str(card.symbol or ""), due_d)
            if rd is None or rp is None:
                card.review_result = {
                    "hit": None,
                    "verdict": "no_price",
                    "reason": f"无法取得回检价（stock_daily 无 {due_d} 及之前收盘）",
                    "baseline_price": baseline_price,
                    "baseline_date": baseline_date.isoformat(),
                    "baseline_source": baseline_source,
                    "review_date": due_d.isoformat(),
                    "reviewed_at": now.isoformat(),
                    "note": "无回检收盘价，跳过命中判定",
                }
                skipped_price += 1
                continue
            # T+1: on_or_before(target) must not collapse to the prediction-day bar,
            # otherwise pct_change=0 masquerades as neutral_unverified instead of no_price.
            if is_t1 and rd <= baseline_date:
                card.review_result = {
                    "hit": None,
                    "verdict": "no_price",
                    "reason": (
                        f"缺 target_date 收盘价（需要晚于 {baseline_date} 的 EOD，"
                        f"stock_daily 在 {due_d} 及之前仅有 {rd}）"
                    ),
                    "baseline_price": baseline_price,
                    "baseline_date": baseline_date.isoformat(),
                    "baseline_source": baseline_source,
                    "review_date": due_d.isoformat(),
                    "reviewed_at": now.isoformat(),
                    "note": "无 target_date 收盘价，跳过命中判定",
                    "horizon": 1,
                    "prediction_date": meta.get("prediction_date"),
                    "target_date": meta.get("target_date"),
                    "side": meta.get("side"),
                }
                if meta.get("score") is not None:
                    card.review_result["prediction_score"] = float(meta["score"])
                skipped_price += 1
                continue

            rr = rev.build_review_result(
                view=str(card.view or "关注"),
                baseline_price=float(baseline_price),
                baseline_date=baseline_date,
                baseline_source=baseline_source,
                review_price=float(rp),
                review_date=rd,
                reviewed_at=now,
                horizon=1 if is_t1 else None,
                score=float(meta["score"]) if meta.get("score") is not None else None,
            )
            if is_t1:
                rr["prediction_date"] = meta.get("prediction_date")
                rr["target_date"] = meta.get("target_date")
                rr["side"] = meta.get("side")
            # 量价/量能背离：回检结果带上口径，便于分口径统计命中率
            if meta.get("kind") == "flow_divergence":
                rr["kind"] = "flow_divergence"
                rr["caliber"] = meta.get("caliber") or "volume_est"
                rr["caliber_label"] = meta.get("caliber_label") or (
                    "真实源" if meta.get("caliber") == "real_main" else "量能估算"
                )
                rr["direction"] = meta.get("direction")
                rr["direction_label"] = meta.get("direction_label")
            card.review_result = rr
            reviewed += 1
            results.append({"id": card.id, "symbol": card.symbol, **rr})

        # Attach daily prediction IC (Spearman score vs next-day return) onto same-day T+1 cards
        by_pred: dict[str, list[AnalysisCard]] = {}
        for card in rows:
            meta = dict(card.meta or {})
            if meta.get("kind") != "t1_prediction":
                continue
            rr = card.review_result if isinstance(card.review_result, dict) else None
            if not rr or rr.get("pct_change") is None or rr.get("prediction_score") is None:
                continue
            key = str(meta.get("prediction_date") or "")
            if key:
                by_pred.setdefault(key, []).append(card)
        for pred_day, group in by_pred.items():
            scores = [float(c.review_result["prediction_score"]) for c in group]  # type: ignore[index]
            rets = [float(c.review_result["pct_change"]) for c in group]  # type: ignore[index]
            ic = spearman_ic(scores, rets)
            for c in group:
                rr = dict(c.review_result or {})
                rr["prediction_ic"] = round(ic, 6) if ic is not None else None
                rr["prediction_ic_n"] = len(group)
                c.review_result = rr

        await db.commit()

    growth = await recompute_growth()
    return {
        "ok": True,
        "reviewed": reviewed,
        "skipped_demo": skipped_demo,
        "skipped_price": skipped_price,
        "skipped_not_due": skipped_not_due,
        "review_again": review_again,
        "results": results[:30],
        "growth": growth,
    }


async def list_growth() -> list[dict[str, Any]]:
    """Role growth for real cards + separate demo isolation summary."""
    # Prefer live recompute so UI always matches cards table
    recomputed = await recompute_growth()
    factory = get_session_factory()
    async with factory() as db:
        demo_cards = (
            await db.execute(select(AnalysisCard).order_by(AnalysisCard.created_at.desc()).limit(200))
        ).scalars().all()
    demo_items = [
        _card_dict(c)
        for c in demo_cards
        if (c.meta or {}).get("demo_polluted") or rev.is_demo_polluted(list(c.evidence or []))
    ]
    pred_growth = await prediction_growth_for_role("quant_researcher")
    out = [
        {
            **g,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "group": "real",
            "dimension": "cards",
        }
        for g in recomputed
    ]
    out.append(
        {
            "role_id": "quant_researcher",
            "dimension": "prediction",
            "group": "prediction",
            "hit_rate": pred_growth.get("hit_rate_30d") or 0.0,
            "cards_total": pred_growth.get("reviewed") or 0,
            "cards_hit": pred_growth.get("hits") or 0,
            "cards_reviewed": pred_growth.get("reviewed") or 0,
            "report": pred_growth.get("report") or "",
            "mean_abs_icir": pred_growth.get("mean_abs_icir"),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    # 背离信号：按口径分开命中率（真实大单 vs 量能估算）
    try:
        from server.research.flow_divergence import divergence_hit_stats_by_caliber

        div_stats = await divergence_hit_stats_by_caliber()
        for cal_key, slot in (div_stats.get("by_caliber") or {}).items():
            out.append(
                {
                    "role_id": "data_analyst",
                    "dimension": "flow_divergence",
                    "caliber": slot.get("caliber") or cal_key,
                    "caliber_label": slot.get("caliber_label"),
                    "cards_total": int(slot.get("cards") or 0),
                    "cards_reviewed": int(slot.get("reviewed") or 0),
                    "cards_hit": int(slot.get("hits") or 0),
                    "hit_rate": slot.get("hit_rate"),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    # Separate group so UI does not render N duplicate "data_analyst" role cards
                    "group": "flow_divergence",
                    "report": (
                        f"背离回检·{slot.get('caliber_label') or cal_key}："
                        f"可判定 {int(slot.get('reviewed') or 0)} · "
                        f"命中 {int(slot.get('hits') or 0)}"
                    ),
                    "note": "背离回检按口径分列，比较真实源 vs 量能估算",
                }
            )
    except Exception:  # noqa: BLE001
        logger.warning("list_growth: divergence hit stats failed", exc_info=True)

    return out + (
        [
            {
                "role_id": "__demo_isolated__",
                "cards_total": len(demo_items),
                "cards_hit": 0,
                "hit_rate": 0.0,
                "demo_isolated": len(demo_items),
                "report": f"演示期卡片（已隔离）共 {len(demo_items)} 张，不计入命中率统计。",
                "group": "demo_isolated",
                "cards": [
                    {
                        "id": c["id"],
                        "symbol": c["symbol"],
                        "title": c["title"],
                        "created_by": c["created_by"],
                        "created_at": c["created_at"],
                    }
                    for c in demo_items[:40]
                ],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
        if demo_items
        else []
    )
