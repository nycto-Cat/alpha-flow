"""Batch factor panel loading + evaluation (mining fast path)."""

from __future__ import annotations

import logging
from typing import Any

from server.research.alt_factors import build_alt_panel, is_alt_expression, parse_alt_expression
from server.research.capital_flow_factors import compute_cf_panels_for_specs
from server.research.date_window import resolve_research_window_iso
from server.research.expr_eval import apply_expression, attach_forward_returns
from server.research.expression_engine import validate_expression
from server.research.factor_mining import (
    MIN_VALID_FACTOR_RATIO,
    PASS_IC,
    PASS_ICIR,
    _evaluate_from_panel,
    _factor_vector,
    _load_panel,
)
from server.research.factors import _CF_FAMILIES as CF_FAMS
from server.research.prediction_replay import (
    _panel_to_factor_cs,
    is_qlib_batchable,
    normalize_factor_formula,
)
from server.storage.db import run_coro_isolated

logger = logging.getLogger(__name__)

_IC_BATCH = 6


def _cs_to_flat_panel(cs: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for d, sym_map in cs.items():
        for sym, val in sym_map.items():
            rows.append({"date": d, "instrument": sym, "factor": val})
    return rows


def load_panels_batch(
    expressions: list[str],
    *,
    start: str | None = None,
    end: str | None = None,
    universe: str = "CSI300",
    horizon: int = 5,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str]]:
    """Load panels for many expressions with one OHLCV base pull + batched qlib fields."""
    from server.plugins.qlib_bridge import query_dataset_features

    start_d, end_d = resolve_research_window_iso(start, end)
    uni = (universe or "CSI300").lower()
    uniq_exprs = list(dict.fromkeys(str(e).strip() for e in expressions if str(e).strip()))
    out: dict[str, list[dict[str, Any]]] = {e: [] for e in uniq_exprs}
    modes: dict[str, str] = {e: "empty" for e in uniq_exprs}

    if not uniq_exprs:
        return out, modes

    logger.info("batch panels: n_exprs=%s window=%s..%s", len(uniq_exprs), start_d, end_d)
    base_tr = query_dataset_features(
        instruments=uni,
        fields=["$close", "$open", "$high", "$low", "$volume", "$amount", "$vwap"],
        start=start_d,
        end=end_d,
    )
    base_panel = list((base_tr.data or {}).get("panel") or [])
    base_mode = str((base_tr.data or {}).get("mode") or "unknown")

    alt_exprs: list[str] = []
    qlib_batch: list[tuple[str, str]] = []
    local_only: list[tuple[str, str]] = []
    cf_specs: list[dict[str, Any]] = []
    cf_expr_map: dict[str, str] = {}

    for expr in uniq_exprs:
        formula = normalize_factor_formula(expr)
        parsed = parse_alt_expression(formula)
        if parsed and parsed.get("family") in CF_FAMS:
            key = f"{parsed['family']}:{parsed['window']}"
            cf_specs.append(
                {
                    "id": key,
                    "family": parsed["family"],
                    "window": int(parsed["window"]),
                    "name": formula,
                }
            )
            cf_expr_map[expr] = key
            continue
        if is_alt_expression(formula):
            alt_exprs.append(expr)
            continue
        if is_qlib_batchable(formula):
            qlib_batch.append((expr, formula))
        else:
            local_only.append((expr, formula))

    for expr, formula in local_only:
        try:
            if not base_panel:
                out[expr] = []
                modes[expr] = "no_base"
                continue
            applied = apply_expression([dict(r) for r in base_panel], formula)
            panel = attach_forward_returns(applied, horizon=horizon)
            out[expr] = panel
            modes[expr] = f"local:{base_mode}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("batch local fail %s: %s", expr[:40], exc)
            out[expr] = []
            modes[expr] = "local_fail"

    for i in range(0, len(qlib_batch), _IC_BATCH):
        chunk = qlib_batch[i : i + _IC_BATCH]
        fields = ["$close", "$open", "$high", "$low", "$volume", "$amount", "$vwap"] + [
            form for _, form in chunk
        ]
        try:
            tr = query_dataset_features(
                instruments=uni,
                fields=fields,
                start=start_d,
                end=end_d,
            )
            panel = list((tr.data or {}).get("panel") or [])
            mode = str((tr.data or {}).get("mode") or base_mode)
            if not panel or "stub" in mode:
                raise RuntimeError(f"batch empty/stub mode={mode}")
            for expr, form in chunk:
                mini: list[dict[str, Any]] = []
                filled = 0
                for r in panel:
                    nr = dict(r)
                    val = r.get(form)
                    if val is None:
                        for k, v in r.items():
                            if str(k) == form or str(k).replace(" ", "") == form.replace(" ", ""):
                                val = v
                                break
                    if val is not None:
                        try:
                            fv = float(val)
                            if fv == fv:
                                nr["factor"] = fv
                                filled += 1
                        except (TypeError, ValueError):
                            pass
                    mini.append(nr)
                if filled < 50 and base_panel:
                    applied = apply_expression([dict(r) for r in base_panel], form)
                    mini = applied
                mini = attach_forward_returns(mini, horizon=horizon)
                out[expr] = mini
                modes[expr] = f"qlib_batch:{mode}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("batch qlib chunk fail: %s — per-expr fallback", exc)
            for expr, form in chunk:
                try:
                    panel, mode = _load_panel(
                        form, start=start_d, end=end_d, universe=universe, horizon=horizon
                    )
                    out[expr] = panel
                    modes[expr] = f"fallback:{mode}"
                except Exception as exc2:  # noqa: BLE001
                    logger.warning("batch fallback fail %s: %s", expr[:40], exc2)
                    out[expr] = []
                    modes[expr] = "fallback_fail"

    if cf_specs:
        try:
            from datetime import date as date_cls

            s = date_cls.fromisoformat(start_d[:10])
            e = date_cls.fromisoformat(end_d[:10])
            cf_panels, _cf_meta = compute_cf_panels_for_specs(
                cf_specs, start=s, end=e, universe=universe
            )
            for expr, key in cf_expr_map.items():
                cs = cf_panels.get(key) or {}
                flat = _cs_to_flat_panel(cs)
                out[expr] = attach_forward_returns(flat, horizon=horizon)
                modes[expr] = "cf_batch"
        except Exception as exc:  # noqa: BLE001
            logger.warning("batch CF fail: %s", exc)
            for expr in cf_expr_map:
                try:
                    panel, mode = _load_panel(
                        expr, start=start_d, end=end_d, universe=universe, horizon=horizon
                    )
                    out[expr] = panel
                    modes[expr] = f"cf_fallback:{mode}"
                except Exception:  # noqa: BLE001
                    out[expr] = []
                    modes[expr] = "cf_fail"

    # Alt (non-CF): group identical expressions; one panel per unique expr
    alt_seen: set[str] = set()
    for expr in alt_exprs:
        if expr in alt_seen:
            continue
        alt_seen.add(expr)
        try:
            async def _load_alt(e: str = expr) -> tuple[list[dict[str, Any]], str]:
                return await build_alt_panel(
                    e, start=start_d, end=end_d, universe=universe, max_instruments=10
                )

            panel, mode = run_coro_isolated(_load_alt, timeout=180)
            panel = attach_forward_returns(list(panel), horizon=horizon)
            out[expr] = panel
            modes[expr] = f"alt:{mode}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("batch alt fail %s: %s", expr[:40], exc)
            out[expr] = []
            modes[expr] = "alt_fail"

    return out, modes


def evaluate_expressions_batch(
    expressions: list[str],
    *,
    start: str | None = None,
    end: str | None = None,
    universe: str = "CSI300",
    horizon: int = 5,
    panels: dict[str, list[dict[str, Any]]] | None = None,
    modes: dict[str, str] | None = None,
    verify_single_tolerance: float | None = None,
) -> dict[str, dict[str, Any]]:
    """Evaluate many expressions; optional pre-loaded panels from load_panels_batch."""
    uniq = list(dict.fromkeys(str(e).strip() for e in expressions if str(e).strip()))
    if panels is None or modes is None:
        panels, modes = load_panels_batch(
            uniq, start=start, end=end, universe=universe, horizon=horizon
        )

    results: dict[str, dict[str, Any]] = {}
    for expr in uniq:
        v = validate_expression(expr)
        if not v.get("ok"):
            results[expr] = {
                "ok": False,
                "passed": False,
                "error": v.get("error"),
                "expression": expr,
            }
            continue
        panel = panels.get(expr) or []
        mode = modes.get(expr, "unknown")
        batch_result = _evaluate_from_panel(
            expr,
            panel,
            mode=mode,
            universe=universe,
            horizon=horizon,
            start=start,
            end=end,
        )
        if (
            verify_single_tolerance is not None
            and batch_result.get("ok")
        ):
            try:
                single = _evaluate_from_panel(
                    expr,
                    _load_panel(expr, start=start, end=end, universe=universe, horizon=horizon)[0],
                    mode="single_verify",
                    universe=universe,
                    horizon=horizon,
                    start=start,
                    end=end,
                )
                if single.get("ok") and batch_result.get("ok"):
                    for key in ("ic", "icir"):
                        bv = batch_result.get(key)
                        sv = single.get(key)
                        if bv is not None and sv is not None and abs(float(bv) - float(sv)) > verify_single_tolerance:
                            logger.warning(
                                "batch/single mismatch %s %s: batch=%s single=%s — using single",
                                expr[:40],
                                key,
                                bv,
                                sv,
                            )
                            batch_result = single
                            batch_result["batch_mismatch"] = True
                            break
            except Exception as exc:  # noqa: BLE001
                logger.debug("single verify skip %s: %s", expr[:30], exc)
        batch_result.pop("panel", None)
        results[expr] = batch_result
    return results


def vectors_from_panels(
    panels: dict[str, list[dict[str, Any]]],
    *,
    last_n_dates: int = 20,
) -> dict[str, list[float]]:
    return {expr: _factor_vector(panel, last_n_dates=last_n_dates) for expr, panel in panels.items()}
