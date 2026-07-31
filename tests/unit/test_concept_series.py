"""Unit tests for concept_series — pure time-series maths for Track 0.

No DB, no I/O. These cover the defects Track 0 exists to fix:
  - partial trailing period inflating a negative velocity
  - missing periods silently collapsing into a one-step diff
  - min-max normalisation derived from the evaluation set (backtest leak)
"""
from __future__ import annotations

from datetime import date

import pytest

from app.analytics.concept_series import (
    NormalizerStats,
    apply_normalizer,
    compute_velocity,
    fit_normalizer,
    is_partial_period,
    moving_average,
    normalize_concept_key,
    zero_fill,
)

# ---------------------------------------------------------------------------
# normalize_concept_key — conservative canonicalisation for dedup
# ---------------------------------------------------------------------------


def test_normalize_concept_key_casefolds() -> None:
    assert normalize_concept_key("Large Language Models") == "large language models"


def test_normalize_concept_key_collapses_internal_whitespace() -> None:
    assert normalize_concept_key("large   language  models") == "large language models"


def test_normalize_concept_key_strips_surrounding_punctuation() -> None:
    assert normalize_concept_key("  (LLMs).  ") == "llms"


def test_normalize_concept_key_treats_hyphen_as_space() -> None:
    assert normalize_concept_key("self-supervised learning") == "self supervised learning"


def test_normalize_concept_key_preserves_internal_alphanumerics() -> None:
    assert normalize_concept_key("GPT-4") == "gpt 4"


def test_normalize_concept_key_empty_string_stays_empty() -> None:
    assert normalize_concept_key("   ") == ""


# ---------------------------------------------------------------------------
# is_partial_period — the "Large Language Models = decelerating" bug
# ---------------------------------------------------------------------------


def test_month_bucket_is_partial_when_corpus_ends_mid_month() -> None:
    # Corpus stops 2026-07-20; the July bucket runs to 2026-08-01 → incomplete
    assert is_partial_period(date(2026, 7, 1), date(2026, 7, 20), "month") is True


def test_month_bucket_is_complete_when_corpus_covers_it() -> None:
    assert is_partial_period(date(2026, 6, 1), date(2026, 7, 20), "month") is False


def test_month_bucket_complete_on_exact_boundary() -> None:
    # Corpus ends exactly at the last instant covered by June
    assert is_partial_period(date(2026, 6, 1), date(2026, 6, 30), "month") is False


def test_week_bucket_is_partial_when_corpus_ends_mid_week() -> None:
    # Week beginning Monday 2026-07-13 runs through Sunday 2026-07-19
    assert is_partial_period(date(2026, 7, 13), date(2026, 7, 16), "week") is True


def test_week_bucket_is_complete_when_corpus_covers_it() -> None:
    assert is_partial_period(date(2026, 7, 13), date(2026, 7, 19), "week") is False


# ---------------------------------------------------------------------------
# zero_fill — missing periods must become 0, not vanish
# ---------------------------------------------------------------------------


def test_zero_fill_inserts_zeros_for_absent_months() -> None:
    observed = {date(2024, 1, 1): 5.0, date(2024, 4, 1): 9.0}
    filled = zero_fill(observed, date(2024, 1, 1), date(2024, 4, 1), "month")
    assert filled == [5.0, 0.0, 0.0, 9.0]


def test_zero_fill_returns_dense_series_unchanged() -> None:
    observed = {date(2024, 1, 1): 1.0, date(2024, 2, 1): 2.0}
    assert zero_fill(observed, date(2024, 1, 1), date(2024, 2, 1), "month") == [1.0, 2.0]


def test_zero_fill_all_absent_yields_all_zeros() -> None:
    filled = zero_fill({}, date(2024, 1, 1), date(2024, 3, 1), "month")
    assert filled == [0.0, 0.0, 0.0]


def test_zero_fill_weekly_bucket_steps_by_seven_days() -> None:
    observed = {date(2024, 1, 1): 3.0, date(2024, 1, 15): 4.0}
    filled = zero_fill(observed, date(2024, 1, 1), date(2024, 1, 15), "week")
    assert filled == [3.0, 0.0, 4.0]


def test_zero_fill_ignores_observations_outside_range() -> None:
    observed = {date(2023, 12, 1): 99.0, date(2024, 1, 1): 1.0}
    assert zero_fill(observed, date(2024, 1, 1), date(2024, 1, 1), "month") == [1.0]


# ---------------------------------------------------------------------------
# moving_average — smoothing so a single spike cannot define the trend
# ---------------------------------------------------------------------------


def test_moving_average_window_one_is_identity() -> None:
    assert moving_average([1.0, 2.0, 3.0], 1) == [1.0, 2.0, 3.0]


def test_moving_average_smooths_over_window() -> None:
    # window 3 over [3,6,9,12] → [(3+6+9)/3, (6+9+12)/3]
    assert moving_average([3.0, 6.0, 9.0, 12.0], 3) == pytest.approx([6.0, 9.0])


def test_moving_average_returns_empty_when_series_shorter_than_window() -> None:
    assert moving_average([1.0, 2.0], 3) == []


# ---------------------------------------------------------------------------
# compute_velocity — smoothed, and immune to the truncation artifact
# ---------------------------------------------------------------------------


def test_velocity_positive_for_sustained_growth() -> None:
    stats = compute_velocity([10.0, 20.0, 30.0, 40.0, 50.0], smoothing_window=1)
    assert stats.velocity == pytest.approx(10.0)


def test_velocity_is_not_dominated_by_a_single_final_dip() -> None:
    # Sustained growth, then one truncated-looking final period.
    # Smoothing must keep the reported velocity positive.
    counts = [10.0, 20.0, 30.0, 40.0, 50.0, 5.0]
    stats = compute_velocity(counts, smoothing_window=3)
    assert stats.velocity > 0


def test_acceleration_positive_when_growth_speeds_up() -> None:
    stats = compute_velocity([0.0, 1.0, 3.0, 6.0, 10.0], smoothing_window=1)
    assert stats.acceleration > 0


def test_trend_accelerating_follows_acceleration_sign() -> None:
    stats = compute_velocity([0.0, 1.0, 3.0, 6.0, 10.0], smoothing_window=1)
    assert stats.trend == "accelerating"


def test_trend_decelerating_when_growth_slows() -> None:
    stats = compute_velocity([0.0, 10.0, 16.0, 19.0, 20.0], smoothing_window=1)
    assert stats.trend == "decelerating"


def test_trend_stable_for_linear_growth() -> None:
    # Constant velocity → zero acceleration → not accelerating, not decelerating
    stats = compute_velocity([10.0, 20.0, 30.0, 40.0], smoothing_window=1)
    assert stats.trend == "stable"


def test_velocity_zero_for_empty_series() -> None:
    stats = compute_velocity([], smoothing_window=1)
    assert stats.velocity == 0.0
    assert stats.acceleration == 0.0
    assert stats.trend == "stable"
    assert stats.periods_of_data == 0


def test_velocity_zero_for_single_period() -> None:
    stats = compute_velocity([42.0], smoothing_window=1)
    assert stats.velocity == 0.0
    assert stats.periods_of_data == 1


def test_periods_of_data_counts_input_periods() -> None:
    stats = compute_velocity([1.0, 2.0, 3.0, 4.0], smoothing_window=1)
    assert stats.periods_of_data == 4


# ---------------------------------------------------------------------------
# The estimator must read the whole series, not its endpoints.
#
# A mean of first differences telescopes: mean(diffs(x)) == (x[-1] - x[0])/(n-1).
# Smoothing hides this but does not remove it, and on a 238-week series it left
# every concept in the live corpus with a near-zero, faintly negative slope.
# ---------------------------------------------------------------------------


def test_velocity_positive_when_series_rises_but_ends_where_it_started() -> None:
    # Endpoint arithmetic reports exactly 0.0 here. A trend line reports growth.
    stats = compute_velocity([0.0, 5.0, 10.0, 15.0, 20.0, 0.0], smoothing_window=1)
    assert stats.velocity > 0


def test_acceleration_positive_when_growth_speeds_up_but_ends_flat() -> None:
    # First differences 1, 5, 9, 13, 1 — endpoints equal, interior clearly rising.
    stats = compute_velocity(
        [0.0, 1.0, 6.0, 15.0, 28.0, 29.0], smoothing_window=1
    )
    assert stats.acceleration > 0


def test_velocity_reflects_middle_of_series_not_just_extremes() -> None:
    # Flat throughout except one spike at each end, which cancel under endpoint maths.
    stats = compute_velocity(
        [10.0, 1.0, 2.0, 3.0, 4.0, 5.0, 10.0], smoothing_window=1
    )
    assert stats.velocity > 0


# ---------------------------------------------------------------------------
# Lookback — momentum is a recent property
# ---------------------------------------------------------------------------


def test_lookback_restricts_velocity_to_the_most_recent_periods() -> None:
    # An old collapse must not define today's momentum.
    counts = [100.0, 0.0, 0.0, 1.0, 2.0, 3.0]
    stats = compute_velocity(counts, smoothing_window=1, lookback=3)
    assert stats.velocity == pytest.approx(1.0)


def test_lookback_longer_than_series_uses_whole_series() -> None:
    stats = compute_velocity([1.0, 2.0, 3.0], smoothing_window=1, lookback=99)
    assert stats.velocity == pytest.approx(1.0)


def test_lookback_does_not_reduce_reported_periods_of_data() -> None:
    """`periods_of_data` measures evidence depth, not the estimation window."""
    stats = compute_velocity([1.0] * 40, smoothing_window=1, lookback=5)
    assert stats.periods_of_data == 40


# ---------------------------------------------------------------------------
# Trend dead-band — the label must be scale-relative
#
# An absolute 1e-9 epsilon on a noisy real-valued second derivative made "stable"
# unreachable: on the live corpus 196 of 264 concepts came back "decelerating" and
# exactly one "stable", because no empirical acceleration is ever exactly zero.
# ---------------------------------------------------------------------------


def test_trend_stable_when_curvature_is_negligible_beside_growth_rate() -> None:
    # Growing ~100/period with a curvature of 1/period — visually a straight line.
    stats = compute_velocity(
        [0.0, 100.0, 201.0, 303.0, 406.0], smoothing_window=1
    )
    assert stats.acceleration > 0  # non-zero, but trivial next to the slope
    assert stats.trend == "stable"


def test_trend_stable_for_flat_noisy_series() -> None:
    # Sampling noise around a constant level must not be reported as a direction.
    stats = compute_velocity(
        [10.0, 11.0, 9.0, 10.0, 11.0, 9.0, 10.0], smoothing_window=1
    )
    assert stats.trend == "stable"


def test_trend_still_fires_when_curvature_is_large_beside_growth_rate() -> None:
    # Growth stalls outright — the dead-band must not swallow a real inflection.
    stats = compute_velocity(
        [0.0, 100.0, 160.0, 190.0, 200.0], smoothing_window=1
    )
    assert stats.trend == "decelerating"


def test_trend_tolerance_of_zero_restores_bare_sign_labelling() -> None:
    stats = compute_velocity(
        [0.0, 100.0, 201.0, 303.0, 406.0], smoothing_window=1, trend_tolerance=0.0
    )
    assert stats.trend == "accelerating"


# ---------------------------------------------------------------------------
# Normalizer — must be fittable on train only (no evaluation-set leak)
# ---------------------------------------------------------------------------


def test_fit_normalizer_captures_observed_range() -> None:
    stats = fit_normalizer([0.0, 5.0, 10.0])
    assert stats.lo == 0.0
    assert stats.hi == 10.0


def test_apply_normalizer_maps_range_to_unit_interval() -> None:
    stats = fit_normalizer([0.0, 10.0])
    assert apply_normalizer([0.0, 5.0, 10.0], stats) == pytest.approx([0.0, 0.5, 1.0])


def test_apply_normalizer_uses_supplied_stats_not_input_range() -> None:
    # The leak this replaces: normalising [2,3] against its own min/max
    # would yield [0,1]. Against train-fitted [0,10] it must not.
    stats = fit_normalizer([0.0, 10.0])
    assert apply_normalizer([2.0, 3.0], stats) == pytest.approx([0.2, 0.3])


def test_apply_normalizer_clamps_values_above_fitted_range() -> None:
    stats = fit_normalizer([0.0, 10.0])
    assert apply_normalizer([20.0], stats) == pytest.approx([1.0])


def test_apply_normalizer_clamps_values_below_fitted_range() -> None:
    stats = fit_normalizer([0.0, 10.0])
    assert apply_normalizer([-5.0], stats) == pytest.approx([0.0])


def test_apply_normalizer_degenerate_range_yields_zeros() -> None:
    stats = fit_normalizer([7.0, 7.0])
    assert apply_normalizer([7.0, 7.0], stats) == [0.0, 0.0]


def test_fit_normalizer_on_empty_is_degenerate() -> None:
    stats = fit_normalizer([])
    assert stats == NormalizerStats(lo=0.0, hi=0.0)
