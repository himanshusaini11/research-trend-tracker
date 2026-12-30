"""Graph and vector search on a database built by the migrations, not by create_all.

Every other test uses plain Postgres, which has neither Apache AGE nor pgvector. These go
through the app's own code. CI runs them in the Database job, which fails if one is
skipped. To run them by hand, see tests/database/guard.py for what the URL must look like.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import ConceptMention, Paper
from app.graph.concept_materializer import ConceptMaterializer
from app.graph.relation_builder import RelationBuilder
from app.graph.schemas import EntityExtractionResult
from app.services.rag import search_similar

_DIMENSIONS = 1024  # paper_embeddings.embedding is vector(1024)
_JAN = datetime(2025, 1, 10, tzinfo=UTC)
_FEB = datetime(2025, 2, 20, tzinfo=UTC)


async def _add_paper(db: AsyncSession, arxiv_id: str, published_at: datetime = _JAN) -> Paper:
    paper = Paper(
        arxiv_id=arxiv_id,
        title=f"Paper {arxiv_id}",
        abstract="An abstract.",
        authors=["Ada"],
        categories=["cs.AI"],
        published_at=published_at,
        ingested_at=published_at,
    )
    db.add(paper)
    await db.flush()
    return paper


async def _add_to_graph(
    db: AsyncSession, arxiv_id: str, concepts: list[str], methods: list[str]
) -> None:
    builder = RelationBuilder(db)
    await builder.setup()
    await builder.build_for_paper(
        arxiv_id=arxiv_id,
        title=f"Paper {arxiv_id}",
        year=2025,
        authors=[("author-1", "Ada")],
        result=EntityExtractionResult(
            arxiv_id=arxiv_id, concepts=concepts, methods=methods, datasets=[]
        ),
    )


def _vector(**weights: float) -> list[float]:
    """A vector that is zero except at the given positions, e.g. _vector(x0=1.0)."""
    values = [0.0] * _DIMENSIONS
    for position, weight in weights.items():
        values[int(position[1:])] = weight
    return values


async def _embed(db: AsyncSession, paper: Paper, vector: list[float]) -> None:
    await db.execute(
        text(
            "INSERT INTO paper_embeddings (paper_id, embedding, embedded_at) "
            "VALUES (:paper_id, CAST(:embedding AS vector), :embedded_at)"
        ),
        {"paper_id": paper.id, "embedding": str(vector), "embedded_at": _JAN},
    )


async def test_graph_edges_become_concept_mentions(migrated_db: AsyncSession) -> None:
    await _add_paper(migrated_db, "2501.00001", _JAN)
    await _add_paper(migrated_db, "2502.00002", _FEB)
    # Left over from an earlier rebuild, so it must disappear.
    migrated_db.add(
        ConceptMention(
            arxiv_id="2501.00001", concept_raw="stale", concept_key="stale", published_at=_JAN
        )
    )
    await migrated_db.flush()

    # "Self-Attention" and "self attention" share one key, so they count once.
    await _add_to_graph(
        migrated_db, "2501.00001",
        concepts=["Self-Attention", "self attention", "Transformers"], methods=["LoRA"],
    )
    await _add_to_graph(migrated_db, "2502.00002", concepts=["Transformers"], methods=[])
    # In the graph but not in the papers table, so it has no publication date and is dropped.
    await _add_to_graph(migrated_db, "2599.99999", concepts=["Orphan"], methods=[])

    written = await ConceptMaterializer().materialize_mentions(migrated_db)

    rows = await migrated_db.execute(
        select(
            ConceptMention.arxiv_id, ConceptMention.concept_key, ConceptMention.published_at
        ).order_by(ConceptMention.arxiv_id, ConceptMention.concept_key)
    )
    assert [tuple(row) for row in rows] == [
        ("2501.00001", "lora", _JAN),
        ("2501.00001", "self attention", _JAN),
        ("2501.00001", "transformers", _JAN),
        ("2502.00002", "transformers", _FEB),
    ]
    assert written == 4


async def test_vector_search_returns_the_nearest_papers(migrated_db: AsyncSession) -> None:
    far = await _add_paper(migrated_db, "2501.00001")
    exact = await _add_paper(migrated_db, "2501.00002")
    near = await _add_paper(migrated_db, "2501.00003")
    await _embed(migrated_db, far, _vector(x0=1.0))
    await _embed(migrated_db, exact, _vector(x1=1.0))
    await _embed(migrated_db, near, _vector(x1=0.8, x2=0.6))  # cosine similarity 0.8

    results = await search_similar(_vector(x1=1.0), top_k=5, min_score=0.5, db=migrated_db)

    assert [(r.paper_id, r.arxiv_id) for r in results] == [
        (exact.id, "2501.00002"), (near.id, "2501.00003"),
    ]
    assert [r.score for r in results] == pytest.approx([1.0, 0.8])


async def test_vector_search_stops_at_top_k(migrated_db: AsyncSession) -> None:
    exact = await _add_paper(migrated_db, "2501.00001")
    near = await _add_paper(migrated_db, "2501.00002")
    await _embed(migrated_db, near, _vector(x1=0.8, x2=0.6))
    await _embed(migrated_db, exact, _vector(x1=1.0))

    results = await search_similar(_vector(x1=1.0), top_k=1, min_score=0.5, db=migrated_db)

    assert [r.arxiv_id for r in results] == ["2501.00001"]
