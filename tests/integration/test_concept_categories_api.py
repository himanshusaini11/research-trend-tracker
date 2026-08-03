"""Integration tests for GET /graph/concept-categories.

Nodes are coloured by the arXiv field that mentions a concept most often. The graph has
no entity types — every node is a concept, and `concept_mentions` does not separate
concepts from methods — so category is the one real taxonomy available to colour by.

The contract that matters is *which* concepts get categorised: the graph draws the
concepts in `velocity_scores`, so this must cover that set. Ranking independently by
mention count instead left most drawn nodes grey.
"""
from __future__ import annotations

from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import ConceptMention, Paper, VelocityScore
from app.core.security import create_access_token


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token({'sub': 'cat-test'})}"}


async def _seed(
    db: AsyncSession,
    *,
    scored: list[str],
    papers: list[tuple[str, list[str]]],
    mentions: list[tuple[str, str]],
) -> None:
    for name in scored:
        db.add(
            VelocityScore(
                concept_name=name,
                velocity=1.0,
                acceleration=0.0,
                trend="stable",
                weeks_of_data=8,
                computed_at=datetime.now(UTC),
            )
        )
    for arxiv_id, cats in papers:
        db.add(
            Paper(
                arxiv_id=arxiv_id,
                title=f"t-{arxiv_id}",
                abstract="a",
                authors=["A"],
                categories=cats,
                published_at=datetime.now(UTC),
                ingested_at=datetime.now(UTC),
            )
        )
    for arxiv_id, key in mentions:
        db.add(
            ConceptMention(
                arxiv_id=arxiv_id,
                concept_raw=key,
                concept_key=key,
                published_at=datetime.now(UTC),
            )
        )
    await db.flush()


async def test_returns_modal_category_for_a_scored_concept(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    await _seed(
        test_db,
        scored=["Transformers"],
        papers=[("p1", ["cs.CL"]), ("p2", ["cs.CL"]), ("p3", ["cs.CV"])],
        mentions=[
            ("p1", "transformers"),
            ("p2", "transformers"),
            ("p3", "transformers"),
        ],
    )

    resp = await test_client.get("/graph/concept-categories", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == [{"concept": "transformers", "category": "cs.CL"}]


async def test_covers_concepts_the_graph_draws_not_the_most_mentioned(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """The defect this pins: a heavily-mentioned concept that is *not* scored must not
    crowd out a scored concept with fewer mentions, because only scored concepts are
    drawn. Ranking by mention count left most visible nodes grey."""
    await _seed(
        test_db,
        scored=["Rare Concept"],
        papers=[("p1", ["cs.LG"]), ("p2", ["cs.LG"]), ("p3", ["cs.CV"])],
        mentions=[
            ("p1", "popular concept"),
            ("p2", "popular concept"),
            ("p3", "rare concept"),
        ],
    )

    resp = await test_client.get("/graph/concept-categories", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == [{"concept": "rare concept", "category": "cs.CV"}]


async def test_scored_concept_with_no_mentions_is_omitted(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """No mentions means no category — the client falls back to trend colouring."""
    await _seed(test_db, scored=["Ghost"], papers=[], mentions=[])

    resp = await test_client.get("/graph/concept-categories", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == []


async def test_matching_is_case_insensitive_against_scores(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """velocity_scores holds display names in Title Case; concept_mentions holds
    normalised lowercase keys. The join has to bridge that, or nothing matches."""
    await _seed(
        test_db,
        scored=["Large Language Models"],
        papers=[("p1", ["cs.CL"])],
        mentions=[("p1", "large language models")],
    )

    resp = await test_client.get("/graph/concept-categories", headers=_auth())

    assert resp.status_code == 200
    assert [r["concept"] for r in resp.json()] == ["large language models"]


async def test_limit_caps_the_result(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    await _seed(
        test_db,
        scored=[f"C{i}" for i in range(5)],
        papers=[(f"p{i}", ["cs.LG"]) for i in range(5)],
        mentions=[(f"p{i}", f"c{i}") for i in range(5)],
    )

    resp = await test_client.get("/graph/concept-categories?limit=2", headers=_auth())

    assert resp.status_code == 200
    assert len(resp.json()) == 2


async def test_unauthenticated_is_rejected(test_client: AsyncClient) -> None:
    resp = await test_client.get("/graph/concept-categories")

    assert resp.status_code == 401
