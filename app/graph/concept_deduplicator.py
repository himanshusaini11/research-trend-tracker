"""Collapse near-duplicate concept names onto a canonical form (Track 0).

The extractor emits "Large Language Models", "large language models (LLMs)" and
"LLMs" as three unrelated graph nodes. `normalize_concept_key` already merges the ones
that differ only by case and punctuation; everything past that needs semantics, which
is what the concept-name embeddings here provide.

Deliberately **name** embeddings, not paper embeddings: there are ~18,650 concepts above
the mention floor versus 337,325 papers, and only 1.5% of papers are embedded at all.
Embedding the vocabulary is minutes of work; embedding the corpus is not.

The similarity threshold is the whole risk. Too low and "graph neural networks" merges
with "recurrent neural networks", destroying the distinction the graph exists to
measure. It is set conservatively and every merge is recorded in `concept_aliases` with
its score, so the decisions stay auditable and reversible rather than being baked
irreversibly into `concept_mentions`.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logger import get_logger
from app.services.embedding import get_embeddings_batch

log = get_logger(__name__)

# Cosine similarity above which two concept names are treated as the same concept.
# 0.94 is a starting point, not a measured constant: it must be validated against the
# audit query before the alias map is trusted. Raise it if unrelated concepts are being
# merged; never lower it without re-running that audit.
_DEFAULT_SIMILARITY = 0.94

_ELIGIBLE_SQL = """
SELECT concept_key, count(*) AS mentions
FROM concept_mentions
GROUP BY concept_key
HAVING count(*) >= :min_mentions
ORDER BY mentions DESC
"""

# `<=>` is cosine distance, so similarity is 1 - distance.
#
# A plain self-join filtered on the threshold cannot use the vector index — Postgres
# would compute all ~174M pairs over 18,650 concepts. The LATERAL form asks for each
# concept's nearest k instead, which is an index probe per row. The cost is that a
# concept with more than k spellings loses the furthest ones; union-find still chains
# them together transitively, so in practice k=10 is ample.
_NEIGHBOURS_SQL = """
SELECT a.concept_key, n.concept_key, 1 - (a.embedding <=> n.embedding) AS similarity
FROM concept_embeddings a
CROSS JOIN LATERAL (
    SELECT b.concept_key, b.embedding
    FROM concept_embeddings b
    WHERE b.concept_key <> a.concept_key
    ORDER BY a.embedding <=> b.embedding
    LIMIT :top_k
) n
WHERE a.concept_key < n.concept_key
  AND 1 - (a.embedding <=> n.embedding) >= :threshold
"""


# Longest token still plausible as an acronym. "mmwave" (6) must pass; "framework" (9)
# and "evolutionary" (12) must not.
_MAX_ACRONYM_LEN = 8

# Never acronyms, and short enough to match anywhere by accident.
_FUNCTION_WORDS = frozenset(
    {
        "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "is", "of",
        "on", "or", "the", "to", "via", "with", "without", "non", "not", "no",
        "semi", "sub", "pre", "post", "multi", "single", "self",
    }
)


def _singular(token: str) -> str:
    """Crude English de-pluralisation, enough to match 'algorithm(s)'.

    Not a stemmer on purpose — stemming "bias" to "bia" merges more than it fixes.
    """
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _is_acronym_of(token: str, letters: str) -> bool:
    """True when `token`'s letters appear in order within `letters`.

    Catches "vae" ⊂ "variational autoencoder" and "iot" ⊂ "internet of things" without
    needing the initials to align to word boundaries — "mmwave" ⊂ "millimeter wave"
    would fail that stricter test.

    Function words are excluded, because their letters turn up in almost any phrase by
    chance: "on" matched "reinf-o-rceme-n-t" and merged "reinforcement learning
    policies" into "on policy reinforcement learning", which is a distinct method.
    """
    if token in _FUNCTION_WORDS:
        return False
    if not 1 < len(token) <= _MAX_ACRONYM_LEN:
        return False
    position = 0
    for char in token:
        position = letters.find(char, position)
        if position < 0:
            return False
        position += 1
    return True


def is_lexical_variant(left: str, right: str) -> bool:
    """True when two concept names are spellings of the same thing.

    Embedding similarity alone cannot separate synonymy from specialization: on the
    live corpus a 0.94 cosine threshold merged "semi automated pipeline" into
    "automated pipeline" (opposite meaning), "evolutionary multi objective
    optimization" into "multi objective optimization" (a distinct subfield), and
    "conditional generative models" into "conditional generative adversarial networks"
    (a superset into a subset). Those pairs score high precisely *because* they share
    almost every token — the differing word is the entire meaning.

    So embeddings propose and this confirms. A pair is accepted only when the names
    differ by word order, pluralisation, or an acronym of the other name. Anything that
    adds a qualifier is rejected, which is conservative: it loses real merges like
    "long tail" / "long tailed" rather than silently fusing distinct concepts.
    """
    left_tokens = {_singular(t) for t in left.split()}
    right_tokens = {_singular(t) for t in right.split()}
    if left_tokens == right_tokens:
        return True

    only_left = left_tokens - right_tokens
    only_right = right_tokens - left_tokens

    if only_left and only_right:
        # "industrial iot" vs "industrial internet of things": one side abbreviates
        # what the other spells out. Exactly one side may be the lone acronym — if both
        # carry unmatched words, they are different concepts.
        return _abbreviates(only_left, right) or _abbreviates(only_right, left)

    extras = only_left or only_right
    counterpart = right if only_left else left
    letters = counterpart.replace(" ", "")
    return all(_is_acronym_of(token, letters) for token in extras)


def _abbreviates(extras: set[str], counterpart: str) -> bool:
    """True when `extras` is a single token acronymising `counterpart`."""
    return len(extras) == 1 and _is_acronym_of(
        next(iter(extras)), counterpart.replace(" ", "")
    )


def build_alias_map(
    pairs: list[tuple[str, str, float]],
    mention_counts: dict[str, int],
    require_lexical_variant: bool = True,
) -> dict[str, str]:
    """Map each duplicate concept name to the canonical name of its cluster.

    Similarity is not transitive but identity is, so the pairs are treated as edges and
    each connected component becomes one concept. This is intentional: if a~b and b~c
    both pass the threshold, splitting them would make the outcome depend on comparison
    order. The cost is that a chain of near-misses can drag two genuinely distinct
    concepts into one component, which is the failure mode the conservative threshold
    and the audit trail in `concept_aliases` exist to catch.

    The canonical member is the most-mentioned one, with the lexicographically smaller
    name breaking ties so the result never depends on input ordering.

    Args:
        require_lexical_variant: Drop pairs that pass the embedding threshold but are
            not spellings of one another — see `is_lexical_variant`. Disable only to
            test the clustering itself.

    Returns:
        ``{alias: canonical}``, excluding canonicals themselves. Concepts with no
        similar neighbour are absent entirely.
    """
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: str, right: str) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    for left, right, _similarity in pairs:
        if require_lexical_variant and not is_lexical_variant(left, right):
            continue
        union(left, right)

    clusters: dict[str, list[str]] = {}
    for node in parent:
        clusters.setdefault(find(node), []).append(node)

    aliases: dict[str, str] = {}
    for members in clusters.values():
        if len(members) < 2:
            continue
        canonical = min(members, key=lambda n: (-mention_counts.get(n, 0), n))
        for member in members:
            if member != canonical:
                aliases[member] = canonical
    return aliases


class ConceptDeduplicator:
    """Embeds concept names and records near-duplicates in `concept_aliases`."""

    def __init__(self, similarity_threshold: float = _DEFAULT_SIMILARITY) -> None:
        self._threshold = similarity_threshold

    async def embed_concepts(
        self,
        session: AsyncSession,
        min_mentions: int = 10,
    ) -> int:
        """Embed every concept above the mention floor into `concept_embeddings`.

        Full rebuild, so re-running after a corpus refresh picks up new concepts and
        drops ones that fell below the floor.

        Returns:
            Number of concepts embedded.
        """
        rows = (
            await session.execute(
                text(_ELIGIBLE_SQL).bindparams(min_mentions=min_mentions)
            )
        ).all()
        keys = [r[0] for r in rows]
        if not keys:
            return 0

        await session.execute(text("DELETE FROM concept_embeddings"))

        embedded_at = datetime.now(UTC)
        written = 0
        batch_size = settings.embed_batch_size
        for start in range(0, len(keys), batch_size):
            batch = keys[start : start + batch_size]
            vectors = await get_embeddings_batch(batch)
            payload = [
                {"concept_key": key, "embedding": str(vector), "embedded_at": embedded_at}
                for key, vector in zip(batch, vectors, strict=True)
                if vector is not None
            ]
            if payload:
                await session.execute(
                    text(
                        "INSERT INTO concept_embeddings (concept_key, embedding, embedded_at)"
                        " VALUES (:concept_key, CAST(:embedding AS vector), :embedded_at)"
                    ),
                    payload,
                )
                written += len(payload)

        log.info("concept_dedup_embed_done", embedded=written, eligible=len(keys))
        return written

    async def build_aliases(
        self,
        session: AsyncSession,
        min_mentions: int = 10,
        top_k: int = 10,
    ) -> int:
        """Cluster the embedded concepts and replace `concept_aliases`.

        Requires `embed_concepts` to have run. Returns the number of aliases recorded —
        i.e. how many concept names collapse into some other name.

        Args:
            top_k: Nearest neighbours examined per concept. See `_NEIGHBOURS_SQL`.
        """
        pairs = [
            (row[0], row[1], float(row[2]))
            for row in (
                await session.execute(
                    text(_NEIGHBOURS_SQL).bindparams(
                        threshold=self._threshold, top_k=top_k
                    )
                )
            ).all()
        ]
        counts = {
            row[0]: int(row[1])
            for row in (
                await session.execute(
                    text(_ELIGIBLE_SQL).bindparams(min_mentions=min_mentions)
                )
            ).all()
        }
        aliases = build_alias_map(pairs, counts)

        await session.execute(text("DELETE FROM concept_aliases"))
        if aliases:
            similarity_by_pair = {
                tuple(sorted((left, right))): score for left, right, score in pairs
            }
            computed_at = datetime.now(UTC)
            await session.execute(
                text(
                    "INSERT INTO concept_aliases"
                    " (alias_key, canonical_key, similarity, computed_at)"
                    " VALUES (:alias_key, :canonical_key, :similarity, :computed_at)"
                ),
                [
                    {
                        "alias_key": alias,
                        "canonical_key": canonical,
                        # Chained merges have no direct score; record 0.0 rather than
                        # inventing one, so the audit query can find them.
                        "similarity": similarity_by_pair.get(
                            tuple(sorted((alias, canonical))), 0.0
                        ),
                        "computed_at": computed_at,
                    }
                    for alias, canonical in aliases.items()
                ],
            )

        log.info(
            "concept_dedup_done",
            pairs_above_threshold=len(pairs),
            aliases_recorded=len(aliases),
            threshold=self._threshold,
        )
        return len(aliases)
