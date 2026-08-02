"""One-off migration: analysis_cards (t1_prediction) → agent_predictions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from server.research.composite import _to_a_code
from server.research.pit_snapshot import price_at_predict_pit, support_5d_pit
from server.storage.models import AgentPrediction, AnalysisCard

logger = logging.getLogger(__name__)

SOURCE = "composite"
DEFAULT_HORIZON = 1


@dataclass
class MigrationStats:
    scanned: int = 0
    would_insert: int = 0
    inserted: int = 0
    skipped_existing: int = 0
    skipped_invalid: int = 0
    side_counts: dict[str, int] = field(default_factory=dict)
    by_predict_date: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def bump_side(self, side: str) -> None:
        self.side_counts[side] = self.side_counts.get(side, 0) + 1

    def bump_date(self, day: str) -> None:
        self.by_predict_date[day] = self.by_predict_date.get(day, 0) + 1


def _parse_iso_date(value: Any) -> date | None:
    if value is None:
        return None
    text = str(value).strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def build_rationale(card: AnalysisCard) -> str:
    evidence = card.evidence or []
    if evidence:
        return "\n".join(str(line) for line in evidence)
    meta = card.meta or {}
    parts = [card.title]
    note = meta.get("confidence_note")
    if note:
        parts.append(str(note))
    return "\n".join(parts)


def review_to_settle(review: dict[str, Any] | None) -> tuple[float | None, bool | None, datetime | None]:
    """Map card review_result → ret_t1 / hit_t1 / settled_at."""
    if not review:
        return None, None, None
    ret = review.get("pct_change")
    hit = review.get("hit")
    ret_f: float | None
    try:
        ret_f = round(float(ret), 6) if ret is not None else None
    except (TypeError, ValueError):
        ret_f = None
    hit_b: bool | None
    if hit is None:
        hit_b = None
    else:
        hit_b = bool(hit)
    settled: datetime | None = None
    reviewed_at = review.get("reviewed_at")
    if reviewed_at:
        try:
            settled = datetime.fromisoformat(str(reviewed_at).replace("Z", "+00:00"))
        except ValueError:
            settled = None
    return ret_f, hit_b, settled


def card_to_prediction_row(card: AnalysisCard) -> dict[str, Any] | None:
    """Map one t1_prediction card to agent_predictions insert dict (no PIT fields yet)."""
    meta = dict(card.meta or {})
    if str(meta.get("kind") or "") != "t1_prediction":
        return None

    predict_date = _parse_iso_date(meta.get("prediction_date"))
    symbol = _to_a_code(str(card.symbol or ""))
    if predict_date is None or not symbol:
        return None

    side = str(meta.get("side") or "").strip().lower()
    if not side:
        side = "long" if str(card.view or "") == "看多" else "short" if str(card.view or "") == "看空" else ""

    try:
        score = float(meta["score"]) if meta.get("score") is not None else None
    except (TypeError, ValueError):
        score = None

    try:
        rank = int(meta["rank"]) if meta.get("rank") is not None else None
    except (TypeError, ValueError):
        rank = None

    try:
        horizon = int(meta.get("horizon") or DEFAULT_HORIZON)
    except (TypeError, ValueError):
        horizon = DEFAULT_HORIZON

    ret_t1, hit_t1, settled_at = review_to_settle(
        card.review_result if isinstance(card.review_result, dict) else None
    )

    return {
        "id": uuid4().hex,
        "predict_date": predict_date,
        "target_date": _parse_iso_date(meta.get("target_date")),
        "symbol": symbol,
        "name": meta.get("name"),
        "direction": side or "long",
        "horizon": horizon,
        "source": SOURCE,
        "confidence": float(card.confidence) if card.confidence is not None else None,
        "rationale": build_rationale(card),
        "rank": rank,
        "price_at_predict": None,
        "support_5d": None,
        "score": score,
        "top_factors": [],
        "ret_t1": ret_t1,
        "ret_t5": None,
        "hit_t1": hit_t1,
        "hit_t5": None,
        "meta": {
            "migrated_from_card_id": card.id,
            "migration": "backfill_agent_predictions_from_cards",
            "card_view": card.view,
            "card_created_at": card.created_at.isoformat() if card.created_at else None,
        },
        "settled_at": settled_at,
    }


def attach_pit_snapshots(row: dict[str, Any]) -> dict[str, Any]:
    """Fill price_at_predict / support_5d using ≤ predict_date data only."""
    predict_date = row["predict_date"]
    symbol = row["symbol"]
    px, px_meta = price_at_predict_pit(symbol, predict_date)
    sup, sup_meta = support_5d_pit(symbol, predict_date)
    row["price_at_predict"] = px
    row["support_5d"] = sup
    meta = dict(row.get("meta") or {})
    meta.update(px_meta)
    meta.update(sup_meta)
    row["meta"] = meta
    return row


def load_t1_prediction_cards(
    db: Any,
    *,
    start: date | None,
    end: date | None,
) -> list[AnalysisCard]:
    rows = (
        db.execute(
            select(AnalysisCard)
            .where(AnalysisCard.meta.contains({"kind": "t1_prediction"}))
            .order_by(AnalysisCard.created_at.asc())
        )
    ).scalars().all()
    if not start and not end:
        return list(rows)
    out: list[AnalysisCard] = []
    for card in rows:
        meta = card.meta or {}
        pd = _parse_iso_date(meta.get("prediction_date"))
        if pd is None:
            continue
        if start and pd < start:
            continue
        if end and pd > end:
            continue
        out.append(card)
    return out


def existing_keys(
    db: Any,
    *,
    start: date | None,
    end: date | None,
) -> set[tuple[date, str, int, str]]:
    stmt = select(
        AgentPrediction.predict_date,
        AgentPrediction.symbol,
        AgentPrediction.horizon,
        AgentPrediction.source,
    )
    if start:
        stmt = stmt.where(AgentPrediction.predict_date >= start)
    if end:
        stmt = stmt.where(AgentPrediction.predict_date <= end)
    rows = db.execute(stmt).all()
    return {(r[0], r[1], r[2], r[3]) for r in rows}


def migrate_cards_to_agent_predictions(
    db: Any,
    *,
    start: date | None = None,
    end: date | None = None,
    dry_run: bool = False,
) -> MigrationStats:
    stats = MigrationStats()
    cards = load_t1_prediction_cards(db, start=start, end=end)
    existing = existing_keys(db, start=start, end=end)

    for card in cards:
        stats.scanned += 1
        meta = card.meta or {}
        predict_date = _parse_iso_date(meta.get("prediction_date"))
        symbol_raw = str(card.symbol or "").strip()
        symbol = _to_a_code(symbol_raw)

        if predict_date is None or not symbol:
            stats.skipped_invalid += 1
            stats.warnings.append(
                f"skip card {card.id}: missing predict_date={meta.get('prediction_date')!r} "
                f"symbol={symbol_raw!r}"
            )
            continue

        try:
            horizon = int(meta.get("horizon") or DEFAULT_HORIZON)
        except (TypeError, ValueError):
            horizon = DEFAULT_HORIZON

        key = (predict_date, symbol, horizon, SOURCE)
        if key in existing:
            stats.skipped_existing += 1
            continue

        row = card_to_prediction_row(card)
        if row is None:
            stats.skipped_invalid += 1
            stats.warnings.append(f"skip card {card.id}: mapping failed")
            continue

        row = attach_pit_snapshots(row)
        stats.would_insert += 1
        stats.bump_side(str(row["direction"]))
        stats.bump_date(predict_date.isoformat())

        if dry_run:
            continue

        db.execute(
            insert(AgentPrediction)
            .values(**row)
            .on_conflict_do_nothing(
                index_elements=["predict_date", "symbol", "horizon", "source"],
            )
        )
        stats.inserted += 1
        existing.add(key)

    if not dry_run:
        db.commit()
    return stats


def format_stats_report(stats: MigrationStats, *, dry_run: bool) -> str:
    mode = "DRY-RUN" if dry_run else "APPLIED"
    lines = [
        f"=== agent_predictions migration ({mode}) ===",
        f"scanned={stats.scanned}",
        f"would_insert={stats.would_insert}",
        f"inserted={stats.inserted}",
        f"skipped_existing={stats.skipped_existing}",
        f"skipped_invalid={stats.skipped_invalid}",
        f"side_distribution={stats.side_counts}",
        f"by_predict_date={dict(sorted(stats.by_predict_date.items()))}",
    ]
    if stats.warnings:
        lines.append(f"warnings({len(stats.warnings)}):")
        for w in stats.warnings[:30]:
            lines.append(f"  - {w}")
        if len(stats.warnings) > 30:
            lines.append(f"  ... and {len(stats.warnings) - 30} more")
    return "\n".join(lines)
