"""Integration tests for ConceptMaterializer stage 2 — weighted co-occurrence.

These run on plain postgres:16 with no Apache AGE. That is the whole point of
splitting the materializer: stage 1 lifts AGE edges into the relational
`concept_mentions` table, and stage 2 — the part with the actual aggregation logic —
then works on ordinary SQL and becomes testable on the existing harness.

The AGE-backed CO_OCCURS_WITH edges these replace had no test coverage at all, which
is how they came to be ~24% duplicated and 19 months out of date.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import ConceptCooccurrence, ConceptMention
from app.graph.concept_materializer import ConceptMaterializer


async def _add_mentions(session: AsyncSession, rows: list[tuple[str, str]]) -> None:
    """Insert (arxiv_id, concept_key) pairs as concept_mentions rows."""
    for arxiv_id, key in rows:
        session.add(
            ConceptMention(
                arxiv_id=arxiv_id,
                concept_raw=key,
                concept_key=key,
                published_at=datetime(2024, 1, 1, tzinfo=UTC),
            )
        )
    await session.flush()


async def _edges(session: AsyncSession) -> dict[tuple[str, str], int]:
    rows = (await session.execute(select(ConceptCooccurrence))).scalars().all()
    return {(r.concept_a, r.concept_b): r.weight for r in rows}


# ---------------------------------------------------------------------------
# Weighting
# ---------------------------------------------------------------------------


async def test_pair_in_one_paper_creates_edge_with_weight_one(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "beta")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {("alpha", "beta"): 1}


async def test_pair_shared_by_two_papers_has_weight_two(test_db: AsyncSession) -> None:
    await _add_mentions(
        test_db,
        [("p1", "alpha"), ("p1", "beta"), ("p2", "alpha"), ("p2", "beta")],
    )

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {("alpha", "beta"): 2}


async def test_concepts_in_different_papers_produce_no_edge(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p2", "beta")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {}


async def test_three_concepts_in_one_paper_produce_three_pairs(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "beta"), ("p1", "gamma")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {
        ("alpha", "beta"): 1,
        ("alpha", "gamma"): 1,
        ("beta", "gamma"): 1,
    }


# ---------------------------------------------------------------------------
# Undirected storage — the reciprocal-edge defect
# ---------------------------------------------------------------------------


async def test_edge_stored_once_not_reciprocally(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "beta"), ("p1", "alpha")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    edges = await _edges(test_db)
    assert list(edges) == [("alpha", "beta")]
    assert ("beta", "alpha") not in edges


async def test_a_concept_never_pairs_with_itself(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p2", "alpha")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {}


# ---------------------------------------------------------------------------
# Idempotency — the defect that inflated AGE edges 4.2x across re-runs
# ---------------------------------------------------------------------------


async def test_rebuild_twice_does_not_double_weights(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "beta")])
    materializer = ConceptMaterializer()

    await materializer.rebuild_cooccurrence(test_db)
    await materializer.rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {("alpha", "beta"): 1}


async def test_rebuild_drops_edges_no_longer_supported(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "beta")])
    materializer = ConceptMaterializer()
    await materializer.rebuild_cooccurrence(test_db)

    await test_db.execute(ConceptMention.__table__.delete())
    await materializer.rebuild_cooccurrence(test_db)

    assert await _edges(test_db) == {}


# ---------------------------------------------------------------------------
# Frequency floor — keeps 1.2M singleton concepts out of the graph
# ---------------------------------------------------------------------------


async def test_min_mentions_excludes_rare_concepts(test_db: AsyncSession) -> None:
    # alpha and beta appear in 2 papers each; rare appears in 1
    await _add_mentions(
        test_db,
        [
            ("p1", "alpha"), ("p1", "beta"), ("p1", "rare"),
            ("p2", "alpha"), ("p2", "beta"),
        ],
    )

    await ConceptMaterializer().rebuild_cooccurrence(test_db, min_mentions=2)

    assert await _edges(test_db) == {("alpha", "beta"): 2}


async def test_min_mentions_of_one_keeps_everything(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "rare")])

    await ConceptMaterializer().rebuild_cooccurrence(test_db, min_mentions=1)

    assert await _edges(test_db) == {("alpha", "rare"): 1}


# ---------------------------------------------------------------------------
# Return value
# ---------------------------------------------------------------------------


async def test_returns_number_of_edges_written(test_db: AsyncSession) -> None:
    await _add_mentions(test_db, [("p1", "alpha"), ("p1", "beta"), ("p1", "gamma")])

    written = await ConceptMaterializer().rebuild_cooccurrence(test_db)

    assert written == 3


async def test_returns_zero_when_no_mentions(test_db: AsyncSession) -> None:
    assert await ConceptMaterializer().rebuild_cooccurrence(test_db) == 0
