#!/usr/bin/env python
"""Rebuild `concept_mentions` and `concept_cooccurrence` from the AGE graph.

Supersedes `scripts/build_cooccurrence.py`, which walked papers one at a time issuing
cypher MERGEs — roughly 28 hours for 43% of the corpus, and it silently stopped at
2024-12-31, leaving 19 months of papers out of the graph entirely. This does the whole
corpus set-based in under a minute, because AGE stores labels as ordinary Postgres
tables and co-occurrence is therefore a self-join.

Both stages fully replace their table, so re-running is safe and idempotent.

    uv run python scripts/rebuild_concept_graph.py
    uv run python scripts/rebuild_concept_graph.py --min-mentions 25
    uv run python scripts/rebuild_concept_graph.py --skip-mentions   # stage 2 only
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.graph.concept_deduplicator import ConceptDeduplicator  # noqa: E402
from app.graph.concept_materializer import ConceptMaterializer  # noqa: E402

# Concepts mentioned fewer times than this are dropped before pairing. 86.5% of the
# extracted vocabulary is singletons, and pairing those produces tens of millions of
# edges that carry no signal — a floor of 10 leaves ~18,650 concepts, which is the
# right order of magnitude for a real field vocabulary.
_DEFAULT_MIN_MENTIONS = 10


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--min-mentions",
        type=int,
        default=_DEFAULT_MIN_MENTIONS,
        help=f"Frequency floor for co-occurrence pairing (default: {_DEFAULT_MIN_MENTIONS})",
    )
    parser.add_argument(
        "--skip-mentions",
        action="store_true",
        help="Reuse the existing concept_mentions table and rebuild edges only",
    )
    parser.add_argument(
        "--dedup",
        action="store_true",
        help="Also embed concept names and rebuild concept_aliases (needs Ollama)",
    )
    parser.add_argument(
        "--similarity",
        type=float,
        default=None,
        help="Cosine similarity threshold for merging concepts (default: module constant)",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=10,
        help="Nearest neighbours examined per concept during dedup (default: 10)",
    )
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()
    materializer = ConceptMaterializer()
    total = 4 if args.dedup else 2

    async with AsyncSessionLocal() as session:
        if args.skip_mentions:
            print(f"[1/{total}] Skipping mention materialization (--skip-mentions)")
        else:
            print(f"[1/{total}] Materializing concept_mentions from AGE…")
            started = time.perf_counter()
            mentions = await materializer.materialize_mentions(session)
            print(f"      {mentions:,} rows in {time.perf_counter() - started:.1f}s")

        print(f"[2/{total}] Rebuilding concept_cooccurrence (min_mentions={args.min_mentions})…")
        started = time.perf_counter()
        edges = await materializer.rebuild_cooccurrence(
            session, min_mentions=args.min_mentions
        )
        print(f"      {edges:,} edges in {time.perf_counter() - started:.1f}s")
        await session.commit()

        if args.dedup:
            deduplicator = (
                ConceptDeduplicator(args.similarity)
                if args.similarity is not None
                else ConceptDeduplicator()
            )

            print(f"[3/{total}] Embedding concept names via Ollama…")
            started = time.perf_counter()
            embedded = await deduplicator.embed_concepts(
                session, min_mentions=args.min_mentions
            )
            # Committed before clustering: embedding is the slow part, and losing it to
            # a failure in the (fast, re-runnable) clustering step would be painful.
            await session.commit()
            print(f"      {embedded:,} concepts in {time.perf_counter() - started:.1f}s")

            print(f"[4/{total}] Clustering near-duplicates…")
            started = time.perf_counter()
            aliases = await deduplicator.build_aliases(
                session, min_mentions=args.min_mentions, top_k=args.top_k
            )
            await session.commit()
            print(f"      {aliases:,} aliases in {time.perf_counter() - started:.1f}s")
            print(
                "\nReview before trusting: "
                "SELECT alias_key, canonical_key, round(similarity::numeric, 3) "
                "FROM concept_aliases ORDER BY similarity LIMIT 40;"
            )

    print("Done.")


if __name__ == "__main__":
    asyncio.run(main())
