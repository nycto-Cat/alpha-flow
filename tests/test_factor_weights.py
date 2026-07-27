"""Unit tests for factor weight learning (base EMA + outcome Bayesian multiplier)."""

from __future__ import annotations

from server.research.factor_weights import (
    base_weight_from_metrics,
    outcome_multiplier_from_counts,
)


def test_compute_base_weight_ema_prefers_recent():
    # ICIR 2.0 / 1.0 / 0.5 (newest first), same-sign IC, high win rate
    base, n, detail = base_weight_from_metrics(
        icirs=[2.0, 1.0, 0.5],
        ics=[0.1, 0.05, 0.02],
        ic_win_rates=[0.6, 0.55, 0.5],
    )
    assert n == 3
    assert detail["mode"] == "ema"
    assert "sign_penalty" not in detail
    # EMA with renormalized (0.4, 0.25, 0.15): (0.8/0.8)*(0.5*2 + 0.3125*1 + 0.1875*0.5)
    # = 0.5*2 + 0.3125*1 + 0.1875*0.5 = 1 + 0.3125 + 0.09375 = 1.40625
    assert 0.5 < base < 2.0
    assert abs(base - 1.40625) < 1e-6
    # Recent weight larger: removing newest drops more than removing oldest
    base_no_new, _, _ = base_weight_from_metrics(
        icirs=[1.0, 0.5],
        ics=[0.05, 0.02],
        ic_win_rates=[0.55, 0.5],
    )
    base_no_old, _, _ = base_weight_from_metrics(
        icirs=[2.0, 1.0],
        ics=[0.1, 0.05],
        ic_win_rates=[0.6, 0.55],
    )
    assert base_no_old > base_no_new


def test_compute_base_weight_sign_inconsistency_penalty():
    base_same, _, d1 = base_weight_from_metrics(
        icirs=[2.0, 1.0, 0.5],
        ics=[0.1, 0.05, 0.02],
        ic_win_rates=[0.6, 0.55, 0.5],
    )
    base_mixed, _, d2 = base_weight_from_metrics(
        icirs=[2.0, 1.0, 0.5],
        ics=[0.1, -0.05, 0.02],
        ic_win_rates=[0.6, 0.55, 0.5],
    )
    assert d2.get("sign_penalty") == 0.5
    assert abs(base_mixed - base_same * 0.5) < 1e-9


def test_outcome_multiplier_n0_neutral():
    m, n, hr, detail = outcome_multiplier_from_counts(0, 0)
    assert m == 1.0
    assert n == 0
    assert hr is None
    assert detail.get("neutral") is True


def test_outcome_multiplier_bayesian_shrinkage():
    # 10 hit / 20 → shrunk = (10+5)/30 = 0.5 → m = 1.0
    m, n, hr, detail = outcome_multiplier_from_counts(10, 10)
    assert n == 20
    assert hr == 0.5
    assert abs(detail["hit_rate_shrunk"] - 0.5) < 1e-9
    assert abs(m - 1.0) < 1e-9
    # Not extreme vs raw 2*0.5 without prior (same here); with skewed:
    m_rawish, _, _, d2 = outcome_multiplier_from_counts(18, 2)
    # shrunk = (18+5)/30 = 0.7667 → m ≈ 1.533 → clamp 1.5
    assert d2["hit_rate_shrunk"] < 18 / 20
    assert m_rawish <= 1.5


def test_outcome_multiplier_high_hits_clamped():
    # 25 hit / 50 → if all hits were 50/50 raw=0.5 m=1.0; use 40/50 for larger m
    m, n, hr, detail = outcome_multiplier_from_counts(40, 10)
    assert n == 50
    assert hr == 0.8
    # shrunk = (40+5)/60 ≈ 0.75 → m = 1.5 (clamp)
    assert m <= 1.5
    assert m >= 1.0
    assert abs(m - 1.5) < 1e-9
