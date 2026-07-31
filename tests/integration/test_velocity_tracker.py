"""Integration tests for VelocityTracker on `concept_mentions`.

These replace `tests/unit/test_velocity_tracker.py`, which mocked the session and so
could only ever assert that the arithmetic matched itself. Every defect the tracker
actually had — the partial trailing bucket, the vanishing gaps, the ANY-token match,
the stale rows — lives in the interaction between the SQL and the maths, which a
mocked session cannot reach.

`concept_mentions` is an ordinary Postgres table, so all of this runs on the existing
postgres:16 harness with no Apache AGE.
"""
from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.velocity_tracker import VelocityTracker
from app.core.models import ConceptMention, VelocityScore

# 2024-01-01 is a Monday, so these line up with date_trunc('week', ...).
_W1 = date(2024, 1, 1)
_W2 = date(2024, 1, 8)
_W3 = date(2024, 1, 15)
_W4 = date(2024, 1, 22)


async def _seed(
    session: AsyncSession,
    concept_key: str,
    points: list[tuple[date, int]],
) -> None:
    """Insert `count` distinct papers mentioning `concept_key` on each given day."""
    for day, count in points:
        for i in range(count):
            session.add(
                ConceptMention(
                    arxiv_id=f"{concept_key[:6]}-{day:%m%d}-{i}",
                    concept_raw=concept_key,
                    concept_key=concept_key,
                    published_at=datetime(day.year, day.month, day.day, tzinfo=UTC),
                )
            )
    await session.flush()


async def _scores(session: AsyncSession) -> dict[str, VelocityScore]:
    rows = (await session.execute(select(VelocityScore))).scalars().all()
    return {r.concept_name: r for r in rows}


# ---------------------------------------------------------------------------
# Core signal
# ---------------------------------------------------------------------------


async def test_growing_concept_has_positive_velocity(test_db: AsyncSession) -> None:
    await _seed(test_db, "alpha", [(_W1, 5), (_W2, 10), (_W3, 15), (_W4, 20)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    assert results[0].velocity == 5.0


async def test_shrinking_concept_has_negative_velocity(test_db: AsyncSession) -> None:
    await _seed(test_db, "alpha", [(_W1, 20), (_W2, 15), (_W3, 10), (_W4, 5)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    assert results[0].velocity == -5.0


async def test_trend_follows_sign_of_acceleration(test_db: AsyncSession) -> None:
    # counts 2, 4, 8, 16 -> velocities 2, 4, 8 -> accelerations 2, 4 -> accelerating
    await _seed(test_db, "alpha", [(_W1, 2), (_W2, 4), (_W3, 8), (_W4, 16)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    assert results[0].trend == "accelerating"


# ---------------------------------------------------------------------------
# The partial trailing bucket — the defect that stored every concept as
# "decelerating" because the newest bucket held a few days of papers.
# ---------------------------------------------------------------------------


async def test_partial_trailing_week_is_excluded(test_db: AsyncSession) -> None:
    # Corpus stops on Wed 2024-01-17, three days into the week beginning 01-15.
    await _seed(test_db, "alpha", [(_W1, 10), (_W2, 20), (date(2024, 1, 17), 2)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    # Counting the stub week would give velocity (2 - 20) = -18 and "decelerating".
    assert results[0].velocity == 10.0
    assert results[0].weeks_of_data == 2


async def test_complete_trailing_week_is_kept(test_db: AsyncSession) -> None:
    # Corpus reaches Sunday 2024-01-21, the final day of the week beginning 01-15.
    await _seed(
        test_db, "alpha", [(_W1, 10), (_W2, 20), (_W3, 5), (date(2024, 1, 21), 1)]
    )

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    assert results[0].weeks_of_data == 3


# ---------------------------------------------------------------------------
# Zero-fill — the old SQL returned only non-empty buckets, so a silent stretch
# collapsed into a single adjacent step.
# ---------------------------------------------------------------------------


async def test_silent_weeks_count_as_zero(test_db: AsyncSession) -> None:
    # Present in week 1, absent in weeks 2 and 3, back in week 4 (which is partial
    # and therefore dropped, leaving a run of [10, 0, 0]).
    await _seed(test_db, "alpha", [(_W1, 10), (_W4, 10)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    # Without zero-fill the series is [10, 10] -> velocity 0 over 2 weeks.
    assert results[0].weeks_of_data == 3
    assert results[0].velocity == -5.0


async def test_series_starts_at_first_mention_not_corpus_start(
    test_db: AsyncSession,
) -> None:
    # "beta" only exists from week 3, so it must not be credited with two weeks of
    # leading zeros just because "alpha" is older.
    await _seed(test_db, "alpha", [(_W1, 1), (_W2, 1), (_W3, 1), (_W4, 1)])
    await _seed(test_db, "beta", [(_W3, 4), (_W4, 8)])

    results = await VelocityTracker(smoothing_window=1).compute(test_db, ["beta"])

    assert results[0].weeks_of_data == 1


# ---------------------------------------------------------------------------
# Concept matching — replaces the ANY(:tokens) match that scored
# "Large Language Models" from rows for the bare token "models".
# ---------------------------------------------------------------------------


async def test_concept_name_is_matched_after_normalisation(
    test_db: AsyncSession,
) -> None:
    await _seed(test_db, "large language models", [(_W1, 5), (_W2, 10), (_W3, 15)])

    results = await VelocityTracker(smoothing_window=1).compute(
        test_db, ["Large Language Models"]
    )

    assert results[0].weeks_of_data == 2
    assert results[0].concept_name == "Large Language Models"


async def test_unrelated_concept_sharing_a_token_is_not_counted(
    test_db: AsyncSession,
) -> None:
    await _seed(test_db, "diffusion models", [(_W1, 50), (_W2, 50), (_W3, 50)])

    results = await VelocityTracker(smoothing_window=1).compute(
        test_db, ["language models"]
    )

    assert results[0].weeks_of_data == 0
    assert results[0].velocity == 0.0


async def test_unknown_concept_returns_zeros(test_db: AsyncSession) -> None:
    await _seed(test_db, "alpha", [(_W1, 5), (_W2, 10)])

    results = await VelocityTracker().compute(test_db, ["nonexistent"])

    assert results[0].velocity == 0.0
    assert results[0].acceleration == 0.0
    assert results[0].trend == "stable"
    assert results[0].weeks_of_data == 0


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


async def test_concepts_are_scored_independently(test_db: AsyncSession) -> None:
    await _seed(test_db, "rising", [(_W1, 5), (_W2, 10), (_W3, 15), (_W4, 20)])
    await _seed(test_db, "falling", [(_W1, 20), (_W2, 15), (_W3, 10), (_W4, 5)])

    results = await VelocityTracker(smoothing_window=1).compute(
        test_db, ["rising", "falling"]
    )

    by_name = {r.concept_name: r for r in results}
    assert by_name["rising"].velocity == 5.0
    assert by_name["falling"].velocity == -5.0


async def test_returns_one_result_per_requested_concept(
    test_db: AsyncSession,
) -> None:
    await _seed(test_db, "alpha", [(_W1, 1), (_W2, 2)])

    results = await VelocityTracker().compute(test_db, ["alpha", "beta", "gamma"])

    assert [r.concept_name for r in results] == ["alpha", "beta", "gamma"]


async def test_empty_concept_list_writes_nothing(test_db: AsyncSession) -> None:
    assert await VelocityTracker().compute(test_db, []) == []
    assert await _scores(test_db) == {}


# ---------------------------------------------------------------------------
# Monthly bucketing
# ---------------------------------------------------------------------------


async def test_month_bucket_aggregates_weeks(test_db: AsyncSession) -> None:
    await _seed(
        test_db,
        "alpha",
        [
            (date(2024, 1, 5), 3), (date(2024, 1, 20), 4),   # Jan = 7
            (date(2024, 2, 5), 10),                          # Feb = 10
            (date(2024, 3, 31), 12),                         # Mar = 12, complete
        ],
    )

    results = await VelocityTracker(bucket="month", smoothing_window=1).compute(
        test_db, ["alpha"]
    )

    assert results[0].weeks_of_data == 3
    assert results[0].velocity == 2.5


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


async def test_scores_are_written_to_velocity_scores(test_db: AsyncSession) -> None:
    await _seed(test_db, "alpha", [(_W1, 5), (_W2, 10), (_W3, 15)])

    await VelocityTracker(smoothing_window=1).compute(test_db, ["alpha"])

    stored = await _scores(test_db)
    assert stored["alpha"].velocity == 5.0
    assert stored["alpha"].trend == "stable"


async def test_recompute_does_not_duplicate_rows(test_db: AsyncSession) -> None:
    await _seed(test_db, "alpha", [(_W1, 5), (_W2, 10), (_W3, 15)])
    tracker = VelocityTracker(smoothing_window=1)

    await tracker.compute(test_db, ["alpha"])
    await tracker.compute(test_db, ["alpha"])

    assert len(await _scores(test_db)) == 1


async def test_stale_concepts_are_purged_on_recompute(test_db: AsyncSession) -> None:
    """Rows from earlier runs skew the min-max normalisation in GraphAnalyzer."""
    test_db.add(
        VelocityScore(
            concept_name="obsolete",
            velocity=999.0,
            acceleration=0.0,
            trend="stable",
            weeks_of_data=99,
            computed_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
    )
    await test_db.flush()
    await _seed(test_db, "alpha", [(_W1, 5), (_W2, 10)])

    await VelocityTracker().compute(test_db, ["alpha"])

    assert set(await _scores(test_db)) == {"alpha"}
