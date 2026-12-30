"""Materialise AGE concept edges into relational tables (Track 0).

Replaces `scripts/build_cooccurrence.py`, which walked papers one at a time issuing
cypher MERGEs. That approach had three defects:

1. It never ran for papers published from 2025 onward, so the co-occurrence graph —
   the sole input to betweenness centrality — stopped at 2024-12-31.
2. Its MERGE was not idempotent in practice, so re-runs multiplied edges (~24%
   duplicates observed; edge count inflated 4.2x with no new papers).
3. Edges carried no weight, so a pair seen once and a pair seen 50,000 times were
   indistinguishable to the centrality algorithm.

AGE stores labels as ordinary Postgres tables, so all of this is set-based SQL. The
work is split in two deliberately:

- `materialize_mentions` touches AGE and cannot run without it.
- `rebuild_cooccurrence` reads only `concept_mentions`, so the aggregation logic is
  testable on plain postgres — see `tests/integration/test_concept_materializer.py`.

Both stages are full rebuilds: they delete before inserting, so running them twice is
indistinguishable from running them once.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import get_logger

log = get_logger(__name__)

# Mirrors app.analytics.concept_series.normalize_concept_key. Both collapse every
# non-alphanumeric run to a single space and trim. Keep the two in step.
_CONCEPT_KEY_SQL = "trim(regexp_replace(lower({col}), '[^a-z0-9]+', ' ', 'g'))"

_MENTIONS_SQL = f"""
WITH edges AS (
    SELECT gp.properties::text::jsonb->>'arxiv_id' AS arxiv_id,
           c.properties::text::jsonb->>'name'      AS concept_raw
    FROM research_graph."MENTIONS" m
    JOIN research_graph."Concept" c  ON c.id  = m.end_id
    JOIN research_graph."Paper"   gp ON gp.id = m.start_id
    UNION ALL
    SELECT gp.properties::text::jsonb->>'arxiv_id',
           c.properties::text::jsonb->>'name'
    FROM research_graph."USES_METHOD" u
    JOIN research_graph."Concept" c  ON c.id  = u.end_id
    JOIN research_graph."Paper"   gp ON gp.id = u.start_id
),
normalized AS (
    SELECT arxiv_id,
           concept_raw,
           {_CONCEPT_KEY_SQL.format(col="concept_raw")} AS concept_key
    FROM edges
    WHERE arxiv_id IS NOT NULL AND concept_raw IS NOT NULL
)
INSERT INTO concept_mentions (arxiv_id, concept_raw, concept_key, published_at)
SELECT DISTINCT ON (n.arxiv_id, n.concept_key)
       n.arxiv_id, n.concept_raw, n.concept_key, p.published_at
FROM normalized n
JOIN papers p ON p.arxiv_id = n.arxiv_id
WHERE n.concept_key <> ''
ORDER BY n.arxiv_id, n.concept_key, n.concept_raw
"""

_COOCCURRENCE_SQL = """
WITH eligible AS (
    SELECT concept_key
    FROM concept_mentions
    GROUP BY concept_key
    HAVING count(*) >= :min_mentions
)
INSERT INTO concept_cooccurrence (concept_a, concept_b, weight, computed_at)
SELECT a.concept_key, b.concept_key, count(*), :computed_at
FROM concept_mentions a
JOIN concept_mentions b
  ON a.arxiv_id = b.arxiv_id
 AND a.concept_key < b.concept_key
JOIN eligible ea ON ea.concept_key = a.concept_key
JOIN eligible eb ON eb.concept_key = b.concept_key
GROUP BY a.concept_key, b.concept_key
"""


class ConceptMaterializer:
    """Rebuilds `concept_mentions` and `concept_cooccurrence` from source data."""

    async def materialize_mentions(self, session: AsyncSession) -> int:
        """Stage 1 — lift AGE MENTIONS + USES_METHOD into `concept_mentions`.

        Requires Apache AGE. The inner join to `papers` is load-bearing: it drops the
        orphan `Paper` nodes present in the graph but absent from the relational table,
        and supplies `published_at` so concept series can be bucketed at any resolution.

        Concepts whose normalised key is empty (pure punctuation) are skipped.

        Returns:
            Number of (paper, concept) rows written.
        """
        conn = await session.connection()
        # graphid comparison operators live in ag_catalog
        await conn.exec_driver_sql("LOAD 'age'")
        await conn.exec_driver_sql('SET search_path = ag_catalog, "$user", public')

        await session.execute(text("DELETE FROM concept_mentions"))
        # Session.execute is typed as Result, but DML returns a CursorResult, which has rowcount.
        result = cast(CursorResult[Any], await session.execute(text(_MENTIONS_SQL)))
        written = result.rowcount or 0

        log.info("concept_materializer_mentions_done", rows_written=written)
        return written

    async def rebuild_cooccurrence(
        self,
        session: AsyncSession,
        min_mentions: int = 1,
    ) -> int:
        """Stage 2 — weighted, undirected co-occurrence from `concept_mentions`.

        Weight is the number of papers containing both concepts. Pairs are stored once
        with ``concept_a < concept_b`` rather than as two reciprocal rows.

        Args:
            min_mentions: Drop concepts mentioned in fewer than this many papers before
                pairing. The corpus carries ~1.4 mentions per concept, so the default of
                1 admits a large singleton tail; raise it to keep the graph meaningful.

        Returns:
            Number of edges written.
        """
        await session.execute(text("DELETE FROM concept_cooccurrence"))
        result = cast(
            CursorResult[Any],
            await session.execute(
                text(_COOCCURRENCE_SQL).bindparams(
                    min_mentions=min_mentions,
                    computed_at=datetime.now(UTC),
                )
            ),
        )
        written = result.rowcount or 0

        log.info(
            "concept_materializer_cooccurrence_done",
            edges_written=written,
            min_mentions=min_mentions,
        )
        return written
