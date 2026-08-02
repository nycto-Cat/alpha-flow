"""Dual-source factor suggestions: model-dominant (contribution) vs stock-specific (|z|)."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from sqlalchemy import select

from server.market.symbol_sources import normalize_symbol
from server.research.agent_predictions import sanitize_top_factors
from server.research.composite import build_composite_day_context
from server.storage.db import get_session_factory
from server.storage.models import AgentPrediction, Factor

_SUGGESTION_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _signed_z_for_symbol(
    *,
    symbol: str,
    factor_id: str,
    factor_zs: dict[str, dict[str, float]],
    meta_by_id: dict[str, dict[str, Any]],
) -> float | None:
    zmap = factor_zs.get(factor_id) or {}
    raw_z = zmap.get(symbol)
    if raw_z is None:
        for k, v in zmap.items():
            if normalize_symbol(k) == symbol:
                raw_z = v
                break
    if raw_z is None or not math.isfinite(float(raw_z)):
        return None
    meta = meta_by_id.get(factor_id) or {}
    z = float(raw_z)
    return -z if meta.get("flip") else z


def _rank_by_z_for_symbol(
    *,
    symbol: str,
    ctx: dict[str, Any],
    limit: int,
    trade_date_iso: str,
    factor_id_by_name: dict[str, str | None],
) -> list[dict[str, Any]]:
    kept: list[str] = list(ctx.get("kept") or [])
    factor_zs: dict[str, dict[str, float]] = ctx.get("factor_zs") or {}
    meta_by_id: dict[str, dict[str, Any]] = ctx.get("meta_by_id") or {}

    scored: list[tuple[str, float]] = []
    for fid in kept:
        signed_z = _signed_z_for_symbol(
            symbol=symbol,
            factor_id=fid,
            factor_zs=factor_zs,
            meta_by_id=meta_by_id,
        )
        if signed_z is None:
            continue
        scored.append((fid, signed_z))

    scored.sort(key=lambda x: abs(x[1]), reverse=True)
    out: list[dict[str, Any]] = []
    for fid, signed_z in scored[: max(1, min(int(limit), 10))]:
        meta = meta_by_id.get(fid) or {}
        name = str(meta.get("name") or fid)
        out.append(
            {
                "id": factor_id_by_name.get(name),
                "name": name,
                "z": round(signed_z, 6),
                "direction": "positive" if signed_z > 0 else "negative",
                "rank_by": "z",
                "trade_date": trade_date_iso,
                "source": "cross_section",
            }
        )
    return out


async def factor_suggestions_for_symbol(symbol: str, *, limit: int = 3) -> dict[str, Any]:
    """Return dual-source factor suggestions for a symbol."""
    sym_norm = normalize_symbol(symbol) or symbol.strip().upper()
    lim = max(1, min(int(limit), 10))
    empty: dict[str, Any] = {
        "symbol": sym_norm,
        "trade_date": None,
        "reason": None,
        "by_contribution": [],
        "by_z": [],
        "overlap_ids": [],
    }

    factory = get_session_factory()
    async with factory() as db:
        row = (
            await db.execute(
                select(AgentPrediction)
                .where(AgentPrediction.symbol == sym_norm)
                .order_by(AgentPrediction.predict_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            alt = symbol.strip().upper()
            if alt != sym_norm:
                row = (
                    await db.execute(
                        select(AgentPrediction)
                        .where(AgentPrediction.symbol == alt)
                        .order_by(AgentPrediction.predict_date.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
        if row is None:
            return {**empty, "reason": "no_prediction"}

        trade_date = row.predict_date
        trade_date_iso = trade_date.isoformat()
        cache_key = (sym_norm, trade_date_iso)
        if cache_key in _SUGGESTION_CACHE:
            cached = _SUGGESTION_CACHE[cache_key]
            return {
                **cached,
                "by_contribution": list(cached.get("by_contribution") or [])[:lim],
                "by_z": list(cached.get("by_z") or [])[:lim],
            }

        tops = sanitize_top_factors(list(row.top_factors or []))
        factor_id_by_name: dict[str, str | None] = {}
        by_contribution: list[dict[str, Any]] = []
        for tf in tops[:lim]:
            name = str(tf.get("name") or "").strip()
            if not name:
                continue
            factor = (await db.execute(select(Factor).where(Factor.name == name))).scalar_one_or_none()
            fid = factor.id if factor else None
            factor_id_by_name[name] = fid
            by_contribution.append(
                {
                    "id": fid,
                    "name": name,
                    "contribution": tf.get("contribution"),
                    "value": tf.get("value"),
                    "z": tf.get("value"),
                    "direction": "positive" if float(tf.get("value") or 0) > 0 else "negative",
                    "rank_by": "contribution",
                    "trade_date": trade_date_iso,
                    "source": "prediction",
                }
            )

        ctx = build_composite_day_context(score_day=trade_date, as_of=trade_date)
        if not ctx.get("ok"):
            result = {
                **empty,
                "symbol": sym_norm,
                "trade_date": trade_date_iso,
                "reason": ctx.get("reason") or "no_cross_section",
                "by_contribution": by_contribution,
            }
            _SUGGESTION_CACHE[cache_key] = result
            return result

        meta_by_id: dict[str, dict[str, Any]] = ctx.get("meta_by_id") or {}
        for fid, meta in meta_by_id.items():
            fname = str(meta.get("name") or "")
            if fname and fname not in factor_id_by_name:
                factor_id_by_name[fname] = fid

        by_z = _rank_by_z_for_symbol(
            symbol=sym_norm,
            ctx=ctx,
            limit=lim,
            trade_date_iso=trade_date_iso,
            factor_id_by_name=factor_id_by_name,
        )

        overlap_ids: list[str] = []
        contrib_ids = {str(x["id"]) for x in by_contribution if x.get("id")}
        for item in by_z:
            iid = item.get("id")
            if iid and str(iid) in contrib_ids:
                overlap_ids.append(str(iid))

        result = {
            "symbol": sym_norm,
            "trade_date": trade_date_iso,
            "reason": None if (by_contribution or by_z) else "empty_suggestions",
            "by_contribution": by_contribution,
            "by_z": by_z,
            "overlap_ids": overlap_ids,
        }
        _SUGGESTION_CACHE[cache_key] = result
        return result


def clear_suggestion_cache() -> None:
    """Test helper: reset in-process memo."""
    _SUGGESTION_CACHE.clear()
