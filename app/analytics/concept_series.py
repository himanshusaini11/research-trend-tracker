"""Pure time-series maths for concept signals (Track 0).

Deliberately free of DB and I/O so the maths is testable in isolation — the
defect this module replaces was untestable because it was welded to SQL.

Fixes three specific defects documented in `store/PREDICTION_ENGINE_PLAN.md` §2:

- **Partial trailing period.** The old velocity was ``counts[-1] - counts[-2]`` over
  buckets that included an incomplete final month, so every concept scored a large
  negative velocity. ``is_partial_period`` lets callers drop that bucket.
- **Vanishing gaps.** The old SQL returned only non-empty buckets, so a four-year gap
  looked like a one-step diff. ``zero_fill`` makes absence explicit.
- **Evaluation-set leak.** The old min-max normalised against whichever rows were in
  hand, so scores were incomparable across runs and leaked in backtests.
  ``fit_normalizer``/``apply_normalizer`` separate fitting from application.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Mapping

Bucket = Literal["week", "month"]
VelocityTrend = Literal["accelerating", "decelerating", "stable"]

_NON_ALNUM = re.compile(r"[^a-z0-9]+")

# Slopes below this magnitude are treated as flat rather than signed.
_TREND_EPSILON = 1e-9


@dataclass(frozen=True)
class NormalizerStats:
    """Fitted min/max used to scale a value into [0, 1]."""

    lo: float
    hi: float


@dataclass(frozen=True)
class VelocityStats:
    """Smoothed first/second derivative of a concept's period counts."""

    velocity: float
    acceleration: float
    trend: VelocityTrend
    periods_of_data: int


def normalize_concept_key(raw: str) -> str:
    """Canonicalise a concept name for exact-match deduplication.

    Deliberately conservative: case-folds, treats every non-alphanumeric run as a
    separator, and collapses whitespace. It does **not** attempt stemming or
    singularisation — "bias" → "bia" style damage is worse than the duplicates it
    would merge. Morphological clustering belongs to the embedding pass.
    """
    return _NON_ALNUM.sub(" ", raw.lower()).strip()


def _period_last_day(period_start: date, bucket: Bucket) -> date:
    """Last calendar day covered by the bucket beginning at ``period_start``."""
    if bucket == "week":
        return period_start + timedelta(days=6)
    _, days_in_month = calendar.monthrange(period_start.year, period_start.month)
    return period_start.replace(day=days_in_month)


def _next_period(period_start: date, bucket: Bucket) -> date:
    """Start of the bucket following ``period_start``."""
    if bucket == "week":
        return period_start + timedelta(days=7)
    if period_start.month == 12:
        return period_start.replace(year=period_start.year + 1, month=1, day=1)
    return period_start.replace(month=period_start.month + 1, day=1)


def is_partial_period(period_start: date, corpus_end: date, bucket: Bucket) -> bool:
    """True when the corpus stops before the bucket's final day.

    This is the guard for the defect that stored "Large Language Models" as
    ``velocity = -3526, decelerating``: the July 2026 bucket held 20 days of papers
    against a full-month baseline.
    """
    return corpus_end < _period_last_day(period_start, bucket)


def zero_fill(
    observed: Mapping[date, float],
    start: date,
    end: date,
    bucket: Bucket,
) -> list[float]:
    """Expand sparse observations into a dense series over [start, end].

    Buckets absent from ``observed`` become ``0.0``. Observations outside the range
    are ignored. ``start`` and ``end`` are both inclusive bucket starts.
    """
    series: list[float] = []
    cursor = start
    while cursor <= end:
        series.append(float(observed.get(cursor, 0.0)))
        cursor = _next_period(cursor, bucket)
    return series


def moving_average(values: list[float], window: int) -> list[float]:
    """Trailing simple moving average. Empty when the series is shorter than window."""
    if window < 1 or len(values) < window:
        return []
    return [
        sum(values[i : i + window]) / window
        for i in range(len(values) - window + 1)
    ]


def _diffs(values: list[float]) -> list[float]:
    return [values[i] - values[i - 1] for i in range(1, len(values))]


def _slope(values: list[float]) -> float:
    """Least-squares slope per period — the average change implied by every point.

    Deliberately not ``mean(_diffs(values))``. That expression telescopes to
    ``(values[-1] - values[0]) / (n - 1)``: an estimator that ignores everything
    between its endpoints while looking as though it averages. Run against the live
    corpus it produced a slope near zero for every concept over 238 weeks, because
    only the first and last buckets were ever consulted.
    """
    n = len(values)
    if n < 2:
        return 0.0

    x_mean = (n - 1) / 2
    y_mean = sum(values) / n
    covariance = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(values))
    variance = sum((i - x_mean) ** 2 for i in range(n))
    return covariance / variance if variance else 0.0


def _mean_abs(values: list[float]) -> float:
    return sum(abs(v) for v in values) / len(values) if values else 0.0


def _classify(
    velocity: float,
    acceleration: float,
    series: list[float],
    tolerance: float,
) -> VelocityTrend:
    """Label the trend, ignoring curvature too small to mean anything.

    The comparison is between two quantities in the same units: how much the velocity
    drifts across the estimation window (``acceleration × periods``) versus the scale
    of the velocity itself. A series growing by 100/week whose growth shifts by 3/week
    over a year is a straight line, and calling that "accelerating" — as an absolute
    ``1e-9`` epsilon did — is false precision, not sensitivity.

    The scale is floored by the mean absolute first difference so that a concept whose
    net velocity is near zero, but which swings widely, is not judged against ~0.
    """
    periods = max(len(series) - 1, 1)
    drift = abs(acceleration) * periods
    scale = max(abs(velocity), _mean_abs(_diffs(series)))

    if scale <= _TREND_EPSILON or drift < tolerance * scale:
        return "stable"
    if acceleration > _TREND_EPSILON:
        return "accelerating"
    if acceleration < -_TREND_EPSILON:
        return "decelerating"
    return "stable"


def compute_velocity(
    counts: list[float],
    smoothing_window: int = 3,
    lookback: int | None = None,
    trend_tolerance: float = 0.25,
) -> VelocityStats:
    """Smoothed velocity and acceleration for a dense period-count series.

    ``velocity`` is the least-squares slope of the smoothed series and
    ``acceleration`` the slope of its first differences, so both read every bucket in
    the estimation window rather than its endpoints.

    ``trend`` follows the sign of ``acceleration``, so the label finally matches the
    field name. The previous implementation returned "accelerating" whenever the last
    two *velocities* were both positive, which is sustained growth, not acceleration.

    Args:
        smoothing_window: Trailing moving-average width applied before differencing.
        lookback: Estimate over only the most recent N periods. Momentum is a recent
            property — a concept that collapsed in 2022 and has grown steadily since
            is accelerating now, whatever its full history averages to. ``None`` uses
            the whole series.
        trend_tolerance: Dead-band for the ``trend`` label, as a fraction of the
            velocity's own scale. See ``_classify``. Set to 0 for bare sign labelling.

    ``periods_of_data`` always reports the full series length: it measures how much
    evidence exists for the concept, which is not the same question as how far back
    the estimate looks.
    """
    periods = len(counts)
    if periods < 2:
        return VelocityStats(0.0, 0.0, "stable", periods)

    window = counts[-lookback:] if lookback is not None else counts
    smoothed = moving_average(window, smoothing_window)
    # Too few periods to smooth — fall back to the raw series rather than report nothing.
    series = smoothed if len(smoothed) >= 2 else window

    velocity = _slope(series)
    acceleration = _slope(_diffs(series))
    trend = _classify(velocity, acceleration, series, trend_tolerance)

    return VelocityStats(velocity, acceleration, trend, periods)


def fit_normalizer(values: list[float]) -> NormalizerStats:
    """Capture the scaling range from a *training* set only.

    Backtests must call this on pre-cutoff data and reuse the result, otherwise the
    normalisation constants encode the evaluation set.
    """
    if not values:
        return NormalizerStats(lo=0.0, hi=0.0)
    return NormalizerStats(lo=min(values), hi=max(values))


def apply_normalizer(values: list[float], stats: NormalizerStats) -> list[float]:
    """Scale into [0, 1] against previously fitted stats, clamping out-of-range values."""
    span = stats.hi - stats.lo
    if span <= 0:
        return [0.0] * len(values)
    return [min(1.0, max(0.0, (v - stats.lo) / span)) for v in values]
