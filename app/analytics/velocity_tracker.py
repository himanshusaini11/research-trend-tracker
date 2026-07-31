"""Velocity tracker — how fast a concept's paper count is changing over time.

Reads `concept_mentions`, which `app.graph.concept_materializer` lifts out of the AGE
graph. The previous implementation read `keyword_counts` instead, and that choice was
the source of four separate defects (all recorded in
`store/PREDICTION_ENGINE_PLAN.md` §2):

1. **Wrong series.** `keyword_counts` holds lowercase TF-IDF unigrams, so the
   multi-word concept "Large Language Models" was matched with
   ``WHERE keyword = ANY(['large','language','models'])`` — summing in every unrelated
   paper about *diffusion* models. Concepts now join on `concept_key`.
2. **Partial trailing bucket.** Velocity was ``counts[-1] - counts[-2]`` across buckets
   that included the in-progress newest one, so a corpus ending mid-month made every
   concept look like it was collapsing. Incomplete buckets are dropped.
3. **Vanishing gaps.** The SQL returned only non-empty buckets, so a year of silence
   became a single step. The series is zero-filled.
4. **Stale rows.** Upserting by `concept_name` left rows from earlier runs behind,
   and those rows then skewed GraphAnalyzer's min-max normalisation. Each run now
   replaces the table.

The arithmetic itself lives in `app.analytics.concept_series` so it can be tested
without a database.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.concept_series import (
    Bucket,
    compute_velocity,
    is_partial_period,
    normalize_concept_key,
    zero_fill,
)
from app.core.logger import get_logger
from app.core.models import VelocityScore
from app.graph.schemas import VelocityResult

log = get_logger(__name__)

# `AT TIME ZONE 'UTC'` keeps bucket boundaries independent of the server's timezone —
# without it the same corpus buckets differently on a machine set to, say, JST.
_PERIOD_COUNTS_SQL = """
SELECT concept_key,
       date_trunc(:bucket, published_at AT TIME ZONE 'UTC')::date AS period,
       count(*) AS mentions
FROM concept_mentions
WHERE concept_key = ANY(:keys)
GROUP BY concept_key, period
"""

_CORPUS_END_SQL = (
    "SELECT max(published_at AT TIME ZONE 'UTC')::date FROM concept_mentions"
)


class VelocityTracker:
    """Computes period-over-period velocity and acceleration for concepts.

    One query covers every requested concept; the previous implementation issued one
    query per concept, which at 18,650 concepts was 18,650 round trips.
    """

    def __init__(
        self,
        bucket: Bucket = "week",
        smoothing_window: int = 4,
        lookback_periods: int | None = 52,
    ) -> None:
        """
        Args:
            bucket: Resolution of the count series. Weekly matches arXiv's publication
                rhythm; monthly is steadier for concepts with thin coverage.
            smoothing_window: Trailing moving-average width applied before
                differencing, so one anomalous bucket cannot define the signal.
            lookback_periods: Estimate momentum over the most recent N buckets — one
                year at the weekly default. The corpus spans about 238 weeks, and a
                slope fitted across all of it answers "how did this concept do since
                2022", not "is it rising now". ``None`` fits the entire history.
        """
        self._bucket = bucket
        self._smoothing_window = smoothing_window
        self._lookback_periods = lookback_periods

    async def compute(
        self,
        session: AsyncSession,
        concept_names: list[str],
    ) -> list[VelocityResult]:
        """Score each concept and replace the contents of `velocity_scores`.

        Returns one result per requested name, in the order requested. Concepts with
        no complete bucket score zero and are reported as "stable" rather than
        omitted, so callers can rely on the result length.
        """
        if not concept_names:
            return []

        keys = {name: normalize_concept_key(name) for name in concept_names}
        series_by_key = await self._load_series(session, sorted(set(keys.values())))
        corpus_end = await self._corpus_end(session)

        results = [
            self._score(name, series_by_key.get(keys[name], {}), corpus_end)
            for name in concept_names
        ]
        await self._persist(session, results)

        log.info(
            "velocity_tracker_done",
            concepts_computed=len(results),
            bucket=self._bucket,
        )
        return results

    async def _load_series(
        self,
        session: AsyncSession,
        keys: list[str],
    ) -> dict[str, dict[date, float]]:
        """Bucketed mention counts per concept key, sparse (empty buckets absent)."""
        rows = (
            await session.execute(
                text(_PERIOD_COUNTS_SQL).bindparams(bucket=self._bucket, keys=keys)
            )
        ).all()

        series: dict[str, dict[date, float]] = {}
        for key, period, mentions in rows:
            series.setdefault(key, {})[period] = float(mentions)
        return series

    async def _corpus_end(self, session: AsyncSession) -> date | None:
        return (await session.execute(text(_CORPUS_END_SQL))).scalar()

    def _score(
        self,
        concept_name: str,
        observed: dict[date, float],
        corpus_end: date | None,
    ) -> VelocityResult:
        counts = self._dense_counts(observed, corpus_end)
        if not counts:
            return VelocityResult(
                concept_name=concept_name,
                velocity=0.0,
                acceleration=0.0,
                trend="stable",
                weeks_of_data=0,
            )

        stats = compute_velocity(
            counts, self._smoothing_window, self._lookback_periods
        )
        return VelocityResult(
            concept_name=concept_name,
            velocity=stats.velocity,
            acceleration=stats.acceleration,
            trend=stats.trend,
            weeks_of_data=stats.periods_of_data,
        )

    def _dense_counts(
        self,
        observed: dict[date, float],
        corpus_end: date | None,
    ) -> list[float]:
        """Zero-filled series from first mention to the last *complete* bucket.

        The series starts at the concept's first appearance rather than the corpus
        start: a concept coined last month has not been "at zero" for four years, and
        padding it that way would drown its actual growth in a flat run. Trailing
        zeros, by contrast, are real signal — a concept that stopped appearing did
        decline — so they are kept.
        """
        if not observed or corpus_end is None:
            return []

        last = self._last_complete_period(corpus_end)
        first = min(observed)
        if last is None or last < first:
            return []
        return zero_fill(observed, first, last, self._bucket)

    def _last_complete_period(self, corpus_end: date) -> date | None:
        """Start of the newest bucket the corpus fully covers.

        This is the guard against the artifact that stored "Large Language Models" at
        ``velocity = -3526``: the newest bucket held 20 days of papers and was compared
        against full ones.
        """
        current = _period_start(corpus_end, self._bucket)
        if not is_partial_period(current, corpus_end, self._bucket):
            return current
        return _previous_period(current, self._bucket)

    async def _persist(
        self,
        session: AsyncSession,
        results: list[VelocityResult],
    ) -> None:
        """Replace `velocity_scores` wholesale.

        A full replace rather than an upsert: concepts that fall out of the graph must
        not linger, because GraphAnalyzer min-max normalises across whatever rows it
        finds and a single stale outlier flattens every live score.
        """
        await session.execute(text("DELETE FROM velocity_scores"))

        computed_at = datetime.now(UTC)
        by_name = {
            r.concept_name: {
                "concept_name": r.concept_name,
                "velocity": r.velocity,
                "acceleration": r.acceleration,
                "trend": r.trend,
                "weeks_of_data": r.weeks_of_data,
                "computed_at": computed_at,
            }
            for r in results
        }
        if by_name:
            await session.execute(
                VelocityScore.__table__.insert(), list(by_name.values())
            )


def _period_start(day: date, bucket: Bucket) -> date:
    """Start of the bucket containing `day`. Weeks begin Monday, as in date_trunc."""
    if bucket == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


def _previous_period(period_start: date, bucket: Bucket) -> date:
    if bucket == "week":
        return period_start - timedelta(days=7)
    if period_start.month == 1:
        return period_start.replace(year=period_start.year - 1, month=12, day=1)
    return period_start.replace(month=period_start.month - 1, day=1)
