"""SelectionCase evidence-chain service (plan §7.1)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard, Backtest, Factor, SelectionCase


def evidence_completeness(case: SelectionCase | dict[str, Any]) -> dict[str, Any]:
    """Score evidence chain layers for UI progress ring."""
    if isinstance(case, dict):
        cards = list(case.get("evidence_card_ids") or [])
        factors = list(case.get("factor_ids") or [])
        backtest_id = case.get("backtest_id")
        risks = list(case.get("risks") or [])
        thesis = str(case.get("thesis") or "")
        stance = str(case.get("stance") or "")
    else:
        cards = list(case.evidence_card_ids or [])
        factors = list(case.factor_ids or [])
        backtest_id = case.backtest_id
        risks = list(case.risks or [])
        thesis = case.thesis or ""
        stance = case.stance or ""

    layers = {
        "conclusion": bool(stance),
        "thesis": bool(thesis.strip()),
        "evidence_cards": len(cards) >= 1,
        "factors": len(factors) >= 1,
        "backtest": bool(backtest_id),
        "risks": len(risks) >= 1,
    }
    filled = sum(1 for v in layers.values() if v)
    total = len(layers)
    return {
        "layers": layers,
        "filled": filled,
        "total": total,
        "ratio": round(filled / total, 3) if total else 0.0,
        "backtest_status": "tested" if backtest_id else "untested",
    }


def case_to_dict(row: SelectionCase, *, enrich: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": row.id,
        "symbol": row.symbol,
        "stance": row.stance,
        "thesis": row.thesis,
        "evidence_card_ids": list(row.evidence_card_ids or []),
        "factor_ids": list(row.factor_ids or []),
        "backtest_id": row.backtest_id,
        "risks": list(row.risks or []),
        "data_asof": row.data_asof.isoformat() if row.data_asof else None,
        "created_by": row.created_by,
        "session_id": row.session_id,
        "review_result": row.review_result,
        "meta": dict(row.meta or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "completeness": evidence_completeness(row),
    }
    return d


async def create_selection_case(
    *,
    symbol: str,
    stance: str = "关注",
    thesis: str = "",
    evidence_card_ids: list[str] | None = None,
    factor_ids: list[str] | None = None,
    backtest_id: str | None = None,
    risks: list[str] | None = None,
    data_asof: datetime | None = None,
    created_by: str = "strategy_manager",
    session_id: str | None = None,
    review_result: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    case_id: str | None = None,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        row = SelectionCase(
            id=case_id or uuid4().hex,
            symbol=symbol.strip().upper(),
            stance=stance or "关注",
            thesis=thesis or "",
            evidence_card_ids=list(evidence_card_ids or []),
            factor_ids=list(factor_ids or []),
            backtest_id=backtest_id,
            risks=list(risks or []),
            data_asof=data_asof or datetime.now(timezone.utc),
            created_by=created_by,
            session_id=session_id,
            review_result=review_result,
            meta=dict(meta or {}),
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return case_to_dict(row)


async def list_cases(
    *,
    symbol: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(SelectionCase).order_by(SelectionCase.created_at.desc())
        if symbol:
            q = q.where(SelectionCase.symbol == symbol.strip().upper())
        q = q.offset(offset).limit(min(limit, 200))
        rows = (await db.execute(q)).scalars().all()
        return {"items": [case_to_dict(r) for r in rows], "count": len(rows)}


async def get_case(case_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SelectionCase, case_id)
        if row is None:
            return None
        detail = case_to_dict(row)
        # Enrich evidence cards / factors / backtest summaries
        cards: list[dict[str, Any]] = []
        for cid in row.evidence_card_ids or []:
            c = await db.get(AnalysisCard, cid)
            if c:
                cards.append(
                    {
                        "id": c.id,
                        "symbol": c.symbol,
                        "title": c.title,
                        "view": c.view,
                        "evidence": list(c.evidence or []),
                        "confidence": c.confidence,
                        "created_by": c.created_by,
                    }
                )
            else:
                cards.append({"id": cid, "missing": True, "title": "卡片缺失"})
        factors: list[dict[str, Any]] = []
        for fid in row.factor_ids or []:
            f = await db.get(Factor, fid)
            if f:
                factors.append(
                    {
                        "id": f.id,
                        "name": f.name,
                        "category": f.category,
                        "status": f.status,
                    }
                )
            else:
                factors.append({"id": fid, "missing": True, "name": "因子缺失"})
        backtest = None
        if row.backtest_id:
            bt = await db.get(Backtest, row.backtest_id)
            if bt:
                backtest = {
                    "id": bt.id,
                    "name": bt.name,
                    "start_date": bt.start_date,
                    "end_date": bt.end_date,
                }
            else:
                backtest = {"id": row.backtest_id, "missing": True}
        detail["evidence_cards"] = cards
        detail["factors"] = factors
        detail["backtest"] = backtest
        return detail


async def link_backtest(case_id: str, backtest_id: str) -> dict[str, Any] | None:
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(SelectionCase, case_id)
        if row is None:
            return None
        row.backtest_id = backtest_id
        await db.commit()
        await db.refresh(row)
        return case_to_dict(row)


async def cases_for_backtest(db: AsyncSession, backtest_id: str) -> list[dict[str, Any]]:
    q = select(SelectionCase).where(SelectionCase.backtest_id == backtest_id)
    rows = (await db.execute(q)).scalars().all()
    return [case_to_dict(r) for r in rows]


async def factor_hit_stats() -> dict[str, Any]:
    """Aggregate SelectionCase ↔ AnalysisCard.review_result hit rates by factor_id."""
    factory = get_session_factory()
    async with factory() as db:
        cases = (await db.execute(select(SelectionCase).limit(500))).scalars().all()
        stats: dict[str, dict[str, Any]] = {}
        for case in cases:
            fids = list(case.factor_ids or [])
            if not fids:
                continue
            # Prefer linked evidence cards' review_result
            hits = 0
            reviewed = 0
            for cid in case.evidence_card_ids or []:
                card = await db.get(AnalysisCard, cid)
                if card is None or not card.review_result:
                    continue
                reviewed += 1
                if bool((card.review_result or {}).get("hit")):
                    hits += 1
            # Fallback: case meta review
            if reviewed == 0 and isinstance(case.meta, dict) and case.meta.get("review"):
                reviewed = 1
                hits = 1 if case.meta["review"].get("hit") else 0
            for fid in fids:
                bucket = stats.setdefault(
                    fid,
                    {"factor_id": fid, "cases": 0, "reviewed": 0, "hits": 0, "hit_rate": 0.0},
                )
                bucket["cases"] += 1
                bucket["reviewed"] += reviewed
                bucket["hits"] += hits
        # enrich names
        items: list[dict[str, Any]] = []
        for fid, b in stats.items():
            f = await db.get(Factor, fid)
            b["factor_name"] = f.name if f else fid
            b["hit_rate"] = round(b["hits"] / b["reviewed"], 4) if b["reviewed"] else None
            items.append(b)
        items.sort(key=lambda x: (-(x["cases"]), x["factor_id"]))
        return {"items": items, "count": len(items)}
