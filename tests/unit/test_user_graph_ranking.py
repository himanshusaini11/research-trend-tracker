"""The user graph router must rank concepts and edges exactly as Counter.most_common does.

The router summed float weights in a Counter, which is typed for whole numbers only.
These tests were written against that version and passed on it, so they pin its order and
its values, ties included. Each one calls the route function with an in-memory session,
because a tie is broken by the order the rows arrive in.
"""
from __future__ import annotations

import random
import uuid
from collections import Counter
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.routers.user_graph import get_user_graph, get_user_velocity, user_predict
from app.core.models import UserConcept, UserGraphEdge, UserPaper

_USER = {"sub": str(uuid.uuid4())}
_PAPERS = [uuid.uuid4() for _ in range(5)]


def _concept(name: str, weight: float, paper: int = 0) -> UserConcept:
    return UserConcept(concept=name, weight=weight, paper_id=_PAPERS[paper])


def _edge(source: str, target: str, weight: float) -> UserGraphEdge:
    return UserGraphEdge(
        source_concept=source, target_concept=target, weight=weight, edge_type="CO_OCCURS_WITH"
    )


def _db(concepts: list[UserConcept], edges: list[UserGraphEdge] | None = None) -> Any:
    """A session that returns the given rows, in the given order."""
    rows = {
        UserConcept: concepts,
        UserGraphEdge: edges or [],
        UserPaper: [UserPaper(filename="paper.pdf")],
    }

    async def _execute(stmt: Any) -> MagicMock:
        result = MagicMock()
        result.scalars.return_value.all.return_value = rows[stmt.column_descriptions[0]["entity"]]
        return result

    return MagicMock(execute=_execute)


async def _prompt_lines(concepts: list[UserConcept], edges: list[UserGraphEdge]) -> list[str]:
    """The ranked "- name: weight" lines that /predict sends to the model."""
    response = MagicMock()
    response.json.return_value = {"response": "{}"}
    client = MagicMock(post=AsyncMock(return_value=response))
    with patch("app.api.routers.user_graph.httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__ = AsyncMock(return_value=client)
        client_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        await user_predict(db=_db(concepts, edges), current_user=_USER)
    prompt = client.post.await_args.kwargs["json"]["prompt"]
    ranked = prompt.split("Based on this personal research corpus")[0]
    return [line for line in ranked.splitlines() if line.startswith("- ")]


# ---------------------------------------------------------------------------
# A small case with the expected answer written out by hand
# ---------------------------------------------------------------------------

# Totals: delta 0.25, alpha 0.75, bravo 0.75, charlie 0.25. That is two ties, and neither
# the alphabet nor the order of arrival alone gives the right ranking.
_TIED = [
    ("delta", 0.25), ("alpha", 0.5), ("bravo", 0.25),
    ("charlie", 0.25), ("alpha", 0.25), ("bravo", 0.5),
]


async def test_graph_ties_keep_the_order_of_first_appearance() -> None:
    body = await get_user_graph(
        limit=200, db=_db([_concept(n, w) for n, w in _TIED]), current_user=_USER
    )

    assert [(n.id, n.weight, n.mention_count) for n in body.nodes] == [
        ("alpha", 0.75, 2), ("bravo", 0.75, 2), ("delta", 0.25, 1), ("charlie", 0.25, 1),
    ]
    assert body.meta == {"total_concepts": 4}


async def test_graph_limit_that_cuts_through_a_tie_keeps_the_first_seen() -> None:
    body = await get_user_graph(
        limit=3, db=_db([_concept(n, w) for n, w in _TIED]), current_user=_USER
    )

    assert [n.id for n in body.nodes] == ["alpha", "bravo", "delta"]
    assert body.meta == {"total_concepts": 4}


async def test_velocity_ties_keep_the_order_of_first_appearance() -> None:
    rows = await get_user_velocity(
        db=_db([_concept(n, w) for n, w in _TIED]), current_user=_USER
    )

    assert [(r.concept_name, r.velocity) for r in rows] == [
        ("alpha", 750.0), ("bravo", 750.0), ("delta", 250.0), ("charlie", 250.0),
    ]


async def test_predict_prompt_ties_keep_the_order_of_first_appearance() -> None:
    edges = [
        _edge("delta", "alpha", 0.25),
        _edge("charlie", "bravo", 0.5),
        _edge("alpha", "delta", 0.25),  # same pair as the first, reversed
        _edge("alpha", "bravo", 0.125),
    ]

    assert await _prompt_lines([_concept(n, w) for n, w in _TIED], edges) == [
        "- alpha: 0.75", "- bravo: 0.75", "- delta: 0.25", "- charlie: 0.25",
        "- alpha ↔ delta: 0.5", "- bravo ↔ charlie: 0.5", "- alpha ↔ bravo: 0.125",
    ]


# ---------------------------------------------------------------------------
# Larger random cases, compared with Counter itself
# ---------------------------------------------------------------------------

# 0.1 + 0.2 and 0.3 differ in the last bit, so near-ties are covered as well as exact ones.
_WEIGHTS = [0.1, 0.2, 0.3, 0.5]


def _most_common(pairs: list[tuple[Any, float]], n: int) -> list[tuple[Any, float]]:
    totals: Any = Counter()
    for key, weight in pairs:
        totals[key] += weight
    return totals.most_common(n)


@pytest.fixture(params=range(5))
def corpus(request: pytest.FixtureRequest) -> tuple[list[UserConcept], list[UserGraphEdge]]:
    """400 rows over up to 260 concepts: past every cut-off, and full of ties."""
    rng = random.Random(request.param)
    names = [f"concept {i}" for i in range(260)]
    concepts = [
        _concept(rng.choice(names), rng.choice(_WEIGHTS), rng.randrange(5)) for _ in range(400)
    ]
    edges = [_edge(*rng.sample(names[:12], 2), rng.choice(_WEIGHTS)) for _ in range(150)]
    return concepts, edges


@pytest.mark.parametrize("limit", [-1, 0, 1, 2, 50, 200, 1000])
async def test_graph_matches_counter(
    corpus: tuple[list[UserConcept], list[UserGraphEdge]], limit: int
) -> None:
    concepts, _ = corpus
    pairs = [(c.concept, c.weight) for c in concepts]
    totals = [total for _, total in _most_common(pairs, 1000)]
    assert len(set(totals)) < len(totals) / 2, "the data must contain many ties"

    body = await get_user_graph(limit=limit, db=_db(concepts), current_user=_USER)

    assert [(n.id, n.weight) for n in body.nodes] == [
        (name, round(total, 6)) for name, total in _most_common(pairs, limit)
    ]


async def test_velocity_matches_counter(
    corpus: tuple[list[UserConcept], list[UserGraphEdge]],
) -> None:
    concepts, _ = corpus
    papers: dict[str, set[uuid.UUID]] = {}
    for c in concepts:
        papers.setdefault(c.concept, set()).add(c.paper_id)
    expected = [
        (name, round(total * 1000, 1), round(round(total * 1000, 1) * (len(papers[name]) / 5), 2))
        for name, total in _most_common([(c.concept, c.weight) for c in concepts], 200)
    ]

    rows = await get_user_velocity(db=_db(concepts), current_user=_USER)

    assert [(r.concept_name, r.velocity) for r in rows] == [
        (name, velocity) for name, velocity, _ in sorted(expected, key=lambda e: e[2], reverse=True)
    ]


async def test_predict_prompt_matches_counter(
    corpus: tuple[list[UserConcept], list[UserGraphEdge]],
) -> None:
    concepts, edges = corpus
    concept_pairs = [(c.concept, c.weight) for c in concepts]
    edge_pairs = [
        (tuple(sorted([e.source_concept, e.target_concept])), e.weight) for e in edges
    ]

    assert await _prompt_lines(concepts, edges) == [
        *(f"- {name}: {round(w, 4)}" for name, w in _most_common(concept_pairs, 20)),
        *(f"- {a} ↔ {b}: {round(w, 5)}" for (a, b), w in _most_common(edge_pairs, 15)),
    ]
