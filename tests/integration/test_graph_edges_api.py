"""Integration tests for GET /graph/edges.

Why this endpoint exists: the frontend currently synthesises graph edges in
`GraphPanel.vue` by intersecting the *words* of two concept names — "Large Language
Models" links to "Language Modeling" because both contain "Language". That is string
overlap, not a relationship, while 713,680 genuine weighted co-occurrence edges sit
unused in `concept_cooccurrence`.

These tests pin the contract that lets the UI draw the real thing.
"""
from __future__ import annotations

from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import ConceptCooccurrence
from app.core.security import create_access_token


def _auth() -> dict[str, str]:
    token = create_access_token({"sub": "edges-test-user"})
    return {"Authorization": f"Bearer {token}"}


async def _add_edges(db: AsyncSession, rows: list[tuple[str, str, int]]) -> None:
    for a, b, w in rows:
        db.add(
            ConceptCooccurrence(
                concept_a=a, concept_b=b, weight=w, computed_at=datetime.now(UTC)
            )
        )
    await db.flush()


async def test_returns_stored_edges(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    await _add_edges(test_db, [("transformers", "attention", 42)])

    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == [
        {"source": "transformers", "target": "attention", "weight": 42}
    ]


async def test_orders_by_weight_descending(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """The UI draws a capped subset, so the cap has to take the strongest edges."""
    await _add_edges(test_db, [("a", "b", 5), ("c", "d", 90), ("e", "f", 30)])

    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert [e["weight"] for e in resp.json()] == [90, 30, 5]


async def test_limit_caps_the_result(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    await _add_edges(test_db, [(f"a{i}", f"b{i}", i + 1) for i in range(10)])

    resp = await test_client.get("/graph/edges?limit=3", headers=_auth())

    assert resp.status_code == 200
    assert len(resp.json()) == 3


async def test_min_weight_filters_weak_edges(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """Weight 1 means the pair co-occurred in exactly one paper — mostly noise at this
    corpus size, and the bulk of the 713,680 rows."""
    await _add_edges(test_db, [("a", "b", 1), ("c", "d", 8)])

    resp = await test_client.get("/graph/edges?min_weight=2", headers=_auth())

    assert resp.status_code == 200
    assert [e["source"] for e in resp.json()] == ["c"]


async def test_min_weight_defaults_to_excluding_singletons(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    await _add_edges(test_db, [("a", "b", 1), ("c", "d", 2)])

    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert [e["source"] for e in resp.json()] == ["c"]


async def test_empty_table_returns_empty_list(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == []


async def test_placeholder_concepts_are_excluded(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """`concept one` / `concept two` are prompt-schema echoes, not concepts.

    They are attached to 12,051 mentions in the live graph and co-occur with each other
    constantly, which made `concept one ↔ concept two` the single heaviest edge in the
    corpus at weight 603 — outranking every genuine relationship. The extractor filters
    these at parse time now, but they remain in historical data, so the read path has to
    drop them too.
    """
    await _add_edges(
        test_db,
        [
            ("concept one", "concept two", 603),
            ("method one", "dataset one", 400),
            ("transformers", "attention", 42),
        ],
    )

    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert resp.json() == [
        {"source": "transformers", "target": "attention", "weight": 42}
    ]


async def test_real_concepts_containing_placeholder_words_survive(
    test_client: AsyncClient, test_db: AsyncSession
) -> None:
    """The filter is exact-match, not substring — "one-shot learning" is a real concept."""
    await _add_edges(test_db, [("one shot learning", "meta learning", 30)])

    resp = await test_client.get("/graph/edges", headers=_auth())

    assert resp.status_code == 200
    assert [e["source"] for e in resp.json()] == ["one shot learning"]


async def test_unauthenticated_is_rejected(test_client: AsyncClient) -> None:
    resp = await test_client.get("/graph/edges")

    assert resp.status_code == 401


async def test_limit_above_maximum_is_rejected(test_client: AsyncClient) -> None:
    resp = await test_client.get("/graph/edges?limit=99999", headers=_auth())

    assert resp.status_code == 422
