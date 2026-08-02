"""Dynamic factor weights from evaluation history + prediction review outcomes."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from server.config import get_settings
from server.research.icir_guard import is_icir_blocked
from server.storage.db import get_session_factory
from server.storage.models import AnalysisCard, Factor, FactorEvaluation, FactorWeight

logger = logging.getLogger(__name__)

_EMA_WEIGHTS = (0.4, 0.25, 0.15, 0.12, 0.08)
_PRIOR_STRENGTH = 10.0
_PRIOR_HIT = 0.5
_NEW_FACTOR_DISCOUNT = 0.7
_CLAMP_LO = 0.5
_CLAMP_HI = 1.5
_CHANGE_LO = 0.5
_CHANGE_HI = 2.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(dt: datetime | date | None) -> datetime:
    if dt is None:
        return _utcnow()
    if isinstance(dt, date) and not isinstance(dt, datetime):
        return datetime(dt.year, dt.month, dt.day, 23, 59, 59, tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _ema_abs_icir(abs_icirs: list[float]) -> float:
    """EMA over up to 5 |ICIR| values (newest first) with fixed scheme renormalized."""
    n = len(abs_icirs)
    if n <= 0:
        return 0.0
    w = list(_EMA_WEIGHTS[:n])
    s = sum(w) or 1.0
    w = [x / s for x in w]
    return float(sum(a * b for a, b in zip(abs_icirs, w)))


def _weight_caps() -> tuple[float, float]:
    s = get_settings()
    return float(s.factor_weight_base_cap), float(s.factor_weight_abs_cap)


def apply_base_cap(base: float, detail: dict[str, Any]) -> float:
    base_cap, _ = _weight_caps()
    if base > base_cap:
        detail["base_capped"] = round(base, 8)
        return base_cap
    return base


def apply_final_caps(
    raw_final: float,
    prev_final: float | None,
) -> tuple[float, dict[str, Any]]:
    """Relative prev±2× clamp then absolute ceiling."""
    _, abs_cap = _weight_caps()
    flags: dict[str, Any] = {}
    final = raw_final
    if prev_final is not None and prev_final > 1e-12:
        lo = prev_final * _CHANGE_LO
        hi = prev_final * _CHANGE_HI
        clamped = max(lo, min(hi, raw_final))
        if abs(clamped - raw_final) > 1e-12:
            flags["rel_clamped"] = True
        final = clamped
    if final > abs_cap:
        flags["abs_capped"] = True
        final = abs_cap
    return float(final), flags


def normalize_final_weights(raw_finals: list[float]) -> list[float]:
    """Sum-to-1 normalization for persisted final_weight column."""
    total = sum(max(0.0, float(x)) for x in raw_finals)
    if total <= 1e-12:
        return [0.0 for _ in raw_finals]
    return [max(0.0, float(x)) / total for x in raw_finals]


def apply_max_share_cap(norm: list[float], max_share: float) -> list[float]:
    """Cap each normalized weight at max_share; redistribute excess proportionally."""
    if not norm or max_share >= 1.0 - 1e-12:
        return list(norm)
    cap = float(max_share)
    w = [max(0.0, float(x)) for x in norm]
    n = len(w)
    if n == 0:
        return w
    # Feasibility: n * cap must be >= 1; else relax to equal-weight ceiling.
    cap = max(cap, 1.0 / n)
    for _ in range(n + 3):
        total = sum(w)
        if total <= 1e-12:
            return [0.0] * n
        w = [x / total for x in w]
        over = [i for i in range(n) if w[i] > cap + 1e-12]
        if not over:
            return w
        excess = sum(w[i] - cap for i in over)
        for i in over:
            w[i] = cap
        under = [i for i in range(n) if w[i] < cap - 1e-12]
        if not under:
            return w
        under_sum = sum(w[i] for i in under)
        if under_sum <= 1e-12:
            add = excess / len(under)
            for i in under:
                w[i] += add
        else:
            for i in under:
                w[i] += excess * (w[i] / under_sum)
    total = sum(w)
    return [x / total for x in w] if total > 1e-12 else w


def normalize_final_weights_with_cap(
    raw_finals: list[float],
    *,
    max_share: float | None = None,
) -> list[float]:
    """Normalize to sum=1, then optionally enforce per-factor max share."""
    norm = normalize_final_weights(raw_finals)
    if max_share is None or max_share >= 1.0:
        return norm
    return apply_max_share_cap(norm, max_share)


def base_weight_from_metrics(
    *,
    icirs: list[float],
    ics: list[float],
    ic_win_rates: list[float],
) -> tuple[float, int, dict[str, Any]]:
    """Pure base-weight calc (newest-first lists). Used by compute_base_weight + unit tests."""
    n_evals = len(icirs)
    detail: dict[str, Any] = {
        "n_evals": n_evals,
        "icirs": list(icirs),
        "ics": list(ics),
        "ic_win_rates": list(ic_win_rates),
    }
    if n_evals == 0:
        return 0.0, 0, {**detail, "reason": "no_evals"}

    abs_icirs = [abs(float(x)) for x in icirs]
    if n_evals == 1:
        base = abs_icirs[0] * _NEW_FACTOR_DISCOUNT
        detail["mode"] = "single_discount"
    else:
        base = _ema_abs_icir(abs_icirs)
        detail["mode"] = "ema"

    signs = {1 if x > 1e-12 else (-1 if x < -1e-12 else 0) for x in ics}
    signs.discard(0)
    if len(signs) > 1:
        base *= 0.5
        detail["sign_penalty"] = 0.5

    mean_win = sum(ic_win_rates) / len(ic_win_rates) if ic_win_rates else 0.0
    detail["mean_ic_win_rate"] = round(mean_win, 6)
    if mean_win < 0.45:
        base *= 0.7
        detail["win_rate_penalty"] = 0.7

    base = apply_base_cap(float(base), detail)
    return float(base), n_evals, detail


def outcome_multiplier_from_counts(hits: int, misses: int) -> tuple[float, int, float | None, dict[str, Any]]:
    """Pure Bayesian multiplier from hit/miss counts."""
    n_cards = int(hits) + int(misses)
    detail: dict[str, Any] = {"hits": int(hits), "misses": int(misses), "n_cards": n_cards}
    if n_cards == 0:
        return 1.0, 0, None, {**detail, "neutral": True}
    raw_hit_rate = hits / n_cards
    hit_rate_shrunk = (hits + _PRIOR_STRENGTH * _PRIOR_HIT) / (n_cards + _PRIOR_STRENGTH)
    m = max(_CLAMP_LO, min(_CLAMP_HI, 2.0 * hit_rate_shrunk))
    detail["raw_hit_rate"] = round(raw_hit_rate, 6)
    detail["hit_rate_shrunk"] = round(hit_rate_shrunk, 6)
    detail["multiplier"] = round(m, 6)
    return float(m), n_cards, float(raw_hit_rate), detail


def compute_base_weight(
    db: Session,
    factor_id: str,
    now: datetime | None = None,
) -> tuple[float, int, dict[str, Any]]:
    """Robust base weight from recent FactorEvaluation |ICIR| history."""
    _ = now
    rows = (
        db.execute(
            select(FactorEvaluation)
            .where(FactorEvaluation.factor_id == factor_id)
            .order_by(FactorEvaluation.created_at.desc())
            .limit(20)
        )
    ).scalars().all()
    evals: list[FactorEvaluation] = []
    for r in rows:
        meta = r.meta if isinstance(r.meta, dict) else {}
        if meta.get("status") == "failed":
            continue
        if is_icir_blocked(meta):
            continue
        if r.icir is None or r.ic is None:
            continue
        evals.append(r)
        if len(evals) >= 5:
            break
    icirs = [float(e.icir) for e in evals]
    ics = [float(e.ic) for e in evals]
    win_rates = [float(e.ic_win_rate) for e in evals]
    return base_weight_from_metrics(icirs=icirs, ics=ics, ic_win_rates=win_rates)


def _card_contributions(card: AnalysisCard) -> list[dict[str, Any]]:
    meta = card.meta if isinstance(card.meta, dict) else {}
    contribs = meta.get("contributions")
    if not isinstance(contribs, list) or not contribs:
        payload = meta.get("payload") if isinstance(meta.get("payload"), dict) else None
        if payload:
            contribs = payload.get("contributions")
    if not isinstance(contribs, list):
        return []
    return [c for c in contribs if isinstance(c, dict)]


def _factor_in_top5_contribs(contribs: list[dict[str, Any]], factor_id: str, factor_name: str | None) -> bool:
    ranked = sorted(contribs, key=lambda c: abs(float(c.get("contrib") or 0.0)), reverse=True)
    top = ranked[:5]
    for c in top:
        cid = str(c.get("factor_id") or "")
        cname = str(c.get("name") or "")
        if cid and cid == factor_id:
            return True
        if factor_name and cname and cname == factor_name:
            return True
    return False


def _review_hit_miss(rr: dict[str, Any]) -> str | None:
    """Return 'hit' | 'miss' | None (skip)."""
    verdict = str(rr.get("verdict") or "").strip().lower()
    if verdict == "hit":
        return "hit"
    if verdict == "miss":
        return "miss"
    if verdict in ("no_price", "neutral_unverified", "skipped", "pending"):
        return None
    if rr.get("hit") is True:
        return "hit"
    if rr.get("hit") is False:
        return "miss"
    return None


def compute_outcome_multiplier(
    db: Session,
    factor_id: str,
    now: datetime | None = None,
) -> tuple[float, int, float | None, dict[str, Any]]:
    """Bayesian-shrunk outcome multiplier from reviewed T+1 prediction cards."""
    _ = now
    factor = db.get(Factor, factor_id)
    fname = factor.name if factor else None

    rows = (
        db.execute(
            select(AnalysisCard).where(AnalysisCard.review_result.is_not(None)).limit(5000)
        )
    ).scalars().all()

    hits = 0
    misses = 0
    for card in rows:
        meta = card.meta if isinstance(card.meta, dict) else {}
        if str(meta.get("kind") or "") != "t1_prediction":
            continue
        rr = card.review_result if isinstance(card.review_result, dict) else None
        if not rr:
            continue
        label = _review_hit_miss(rr)
        if label is None:
            continue
        contribs = _card_contributions(card)
        if not contribs:
            continue
        if not _factor_in_top5_contribs(contribs, factor_id, fname):
            continue
        if label == "hit":
            hits += 1
        else:
            misses += 1

    return outcome_multiplier_from_counts(hits, misses)


def _latest_weight_row(db: Session, factor_id: str, *, as_of: datetime | None = None) -> FactorWeight | None:
    stmt = select(FactorWeight).where(FactorWeight.factor_id == factor_id)
    if as_of is not None:
        stmt = stmt.where(FactorWeight.computed_at <= as_of)
    stmt = stmt.order_by(FactorWeight.computed_at.desc()).limit(1)
    return db.execute(stmt).scalar_one_or_none()


def load_learned_weights_as_of_sync(
    factor_ids: list[str],
    *,
    as_of: datetime | date | None = None,
) -> dict[str, dict[str, Any]]:
    """Map factor_id → {final_weight, weight_source, ...} for computed_at <= as_of."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    if not url or not factor_ids:
        return {}
    cutoff = _as_aware(as_of) if as_of is not None else None
    engine = create_engine(url, pool_pre_ping=True)
    SessionLocal = sessionmaker(engine, expire_on_commit=False)
    out: dict[str, dict[str, Any]] = {}
    try:
        with SessionLocal() as db:
            for fid in factor_ids:
                row = _latest_weight_row(db, fid, as_of=cutoff)
                if row is None:
                    continue
                out[fid] = {
                    "final_weight": float(row.final_weight),
                    "base_weight": float(row.base_weight),
                    "outcome_multiplier": float(row.outcome_multiplier),
                    "computed_at": row.computed_at.isoformat() if row.computed_at else None,
                    "weight_source": "learned",
                }
    finally:
        engine.dispose()
    return out


async def run_reweight(*, as_of: datetime | None = None, job_id: str | None = None) -> dict[str, Any]:
    """Recompute and append FactorWeight for all valid factors; publish summary."""
    from server.scheduler.publish import publish_proactive

    now = _as_aware(as_of) if as_of is not None else _utcnow()
    factory = get_session_factory()
    processed = 0
    up = down = flat = 0
    changes: list[dict[str, Any]] = []
    decay_suggestions: list[dict[str, Any]] = []

    async with factory() as db:
        factors = (
            await db.execute(select(Factor).where(Factor.status == "valid").order_by(Factor.name.asc()))
        ).scalars().all()

        pending: list[dict[str, Any]] = []

        for f in factors:
            fid = f.id
            fname = f.name

            def _base(sync_db: Session, _fid: str = fid) -> tuple[float, int, dict[str, Any]]:
                return compute_base_weight(sync_db, _fid, now)

            def _out(sync_db: Session, _fid: str = fid) -> tuple[float, int, float | None, dict[str, Any]]:
                return compute_outcome_multiplier(sync_db, _fid, now)

            def _prev(sync_db: Session, _fid: str = fid) -> FactorWeight | None:
                return _latest_weight_row(sync_db, _fid)

            base, n_evals, base_detail = await db.run_sync(_base)
            m, n_cards, raw_hr, out_detail = await db.run_sync(_out)
            raw_final = float(base) * float(m)
            prev = await db.run_sync(_prev)
            prev_final = float(prev.final_weight) if prev is not None else None
            final_capped, cap_flags = apply_final_caps(raw_final, prev_final)

            pending.append(
                {
                    "factor_id": fid,
                    "name": fname,
                    "base": float(base),
                    "m": float(m),
                    "n_evals": n_evals,
                    "n_cards": n_cards,
                    "raw_hr": raw_hr,
                    "base_detail": base_detail,
                    "out_detail": out_detail,
                    "raw_final": raw_final,
                    "final_capped": final_capped,
                    "cap_flags": cap_flags,
                    "prev_final": prev_final,
                }
            )

        max_share = float(get_settings().factor_weight_max_share)
        norm_finals = normalize_final_weights_with_cap(
            [p["final_capped"] for p in pending],
            max_share=max_share,
        )
        weight_sum = sum(norm_finals)

        for p, final_norm in zip(pending, norm_finals):
            fid = p["factor_id"]
            fname = p["name"]
            prev_final = p["prev_final"]
            final = final_norm
            raw_final = p["raw_final"]
            final_capped = p["final_capped"]

            row = FactorWeight(
                factor_id=fid,
                computed_at=now,
                base_weight=p["base"],
                outcome_multiplier=p["m"],
                final_weight=float(final),
                n_evals=int(p["n_evals"]),
                n_cards=int(p["n_cards"]),
                hit_rate=p["raw_hr"],
                meta={
                    "base_detail": p["base_detail"],
                    "outcome_detail": p["out_detail"],
                    "raw_final": round(raw_final, 8),
                    "raw_capped": round(final_capped, 8),
                    "normalized": True,
                    "weight_sum_pre_norm": round(weight_sum, 8),
                    **p["cap_flags"],
                    "prev_final": prev_final,
                    "factor_name": fname,
                },
            )
            db.add(row)
            processed += 1

            delta = None if prev_final is None else final - prev_final
            if delta is None:
                direction = "new"
            elif abs(delta) < 1e-9:
                direction = "flat"
                flat += 1
            elif delta > 0:
                direction = "up"
                up += 1
            else:
                direction = "down"
                down += 1

            changes.append(
                {
                    "factor_id": fid,
                    "name": fname,
                    "prev": prev_final,
                    "final": round(final, 6),
                    "raw_capped": round(final_capped, 6),
                    "delta": None if delta is None else round(delta, 6),
                    "direction": direction,
                }
            )
            n_cards = int(p["n_cards"])
            raw_hr = p["raw_hr"]
            if n_cards >= 20 and raw_hr is not None and raw_hr < 0.45:
                decay_suggestions.append(
                    {
                        "factor_id": fid,
                        "name": fname,
                        "n_cards": n_cards,
                        "hit_rate": round(raw_hr, 4),
                        "suggestion": "consider_decay",
                    }
                )

        await db.commit()

    changes_sorted = sorted(
        changes,
        key=lambda x: abs(x["delta"] if x["delta"] is not None else x["final"]),
        reverse=True,
    )
    top10 = changes_sorted[:10]
    summary = {
        "ok": True,
        "computed_at": now.isoformat(),
        "processed": processed,
        "up": up,
        "down": down,
        "flat": flat,
        "top_changes": top10,
        "decay_suggestions": decay_suggestions,
    }
    body_lines = [
        f"【因子权重重估】处理 {processed} 个 valid 因子；",
        f"上调 {up} / 下调 {down} / 持平 {flat}。",
    ]
    if top10:
        body_lines.append("变动 Top：")
        for c in top10[:5]:
            body_lines.append(
                f"- {c['name']}: {c['prev']} → {c['final']} ({c['direction']})"
            )
    if decay_suggestions:
        body_lines.append(f"衰减建议 {len(decay_suggestions)} 个（仅报告，不改状态）。")
    try:
        pub = await publish_proactive(
            job_id=job_id or "builtin_factor_reweight",
            title="因子权重重估完成",
            body="\n".join(body_lines),
            role_id="quant_researcher",
        )
        summary["publish"] = pub
    except Exception:  # noqa: BLE001
        logger.exception("factor reweight publish failed")
    return summary


async def list_latest_factor_weights(*, limit: int = 100) -> list[dict[str, Any]]:
    """Latest snapshot per factor, ordered by final_weight desc."""
    factory = get_session_factory()
    lim = max(1, min(int(limit), 500))
    async with factory() as db:
        factors = (
            await db.execute(select(Factor).where(Factor.status == "valid"))
        ).scalars().all()
        items: list[dict[str, Any]] = []
        for f in factors:
            row = (
                await db.execute(
                    select(FactorWeight)
                    .where(FactorWeight.factor_id == f.id)
                    .order_by(FactorWeight.computed_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if row is None:
                continue
            items.append(
                {
                    "factor_id": f.id,
                    "name": f.name,
                    "base_weight": float(row.base_weight),
                    "outcome_multiplier": float(row.outcome_multiplier),
                    "final_weight": float(row.final_weight),
                    "n_evals": int(row.n_evals),
                    "n_cards": int(row.n_cards),
                    "hit_rate": float(row.hit_rate) if row.hit_rate is not None else None,
                    "computed_at": row.computed_at.isoformat() if row.computed_at else None,
                }
            )
        items.sort(key=lambda x: x["final_weight"], reverse=True)
        return items[:lim]
