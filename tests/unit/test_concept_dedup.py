"""Unit tests for concept alias clustering.

The clustering decision — which of several near-identical concept names becomes the
canonical one — is pure set logic, so it is tested here without pgvector. Only the
nearest-neighbour query itself needs the vector index, and that is a thin projection
over these results.
"""
from __future__ import annotations

from app.graph.concept_deduplicator import build_alias_map, is_lexical_variant


# ---------------------------------------------------------------------------
# is_lexical_variant — the guard against embedding similarity mistaking
# specialization and negation for synonymy.
#
# Every case below was observed in the live 0.94-threshold run.
# ---------------------------------------------------------------------------


def test_plural_is_a_variant() -> None:
    assert is_lexical_variant("heuristic algorithm", "heuristic algorithms")


def test_ies_plural_is_a_variant() -> None:
    assert is_lexical_variant("conditional probability", "conditional probabilities")


def test_word_order_is_a_variant() -> None:
    assert is_lexical_variant("llms large language models", "large language models llms")


def test_trailing_acronym_is_a_variant() -> None:
    assert is_lexical_variant("variational autoencoders vae", "variational autoencoder")


def test_expanded_acronym_is_a_variant() -> None:
    assert is_lexical_variant("industrial iot", "industrial internet of things")


def test_negating_qualifier_is_not_a_variant() -> None:
    assert not is_lexical_variant("semi automated pipeline", "automated pipeline")


def test_narrowing_qualifier_is_not_a_variant() -> None:
    assert not is_lexical_variant(
        "evolutionary multi objective optimization", "multi objective optimization"
    )
    assert not is_lexical_variant("retinal fundus images", "fundus images")


def test_hypernym_pair_is_not_a_variant() -> None:
    assert not is_lexical_variant(
        "conditional generative models", "conditional generative adversarial networks"
    )


def test_added_noun_is_not_a_variant() -> None:
    assert not is_lexical_variant("active learning framework", "active learning")
    assert not is_lexical_variant("pre training phase", "pre training")


def test_sibling_concepts_are_not_variants() -> None:
    assert not is_lexical_variant("graph neural networks", "recurrent neural networks")


def test_function_word_is_not_treated_as_an_acronym() -> None:
    """`on policy` RL is a specific method, not RL policies in general."""
    assert not is_lexical_variant(
        "reinforcement learning policies", "on policy reinforcement learning"
    )


def test_short_genuine_acronym_is_still_a_variant() -> None:
    assert is_lexical_variant("neural network nn", "neural networks nns")


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


def test_lexical_guard_rejects_a_similar_but_distinct_pair() -> None:
    aliases = build_alias_map(
        pairs=[("automated pipeline", "semi automated pipeline", 0.94)],
        mention_counts={"automated pipeline": 100, "semi automated pipeline": 10},
    )

    assert aliases == {}


def test_lexical_guard_can_be_disabled() -> None:
    aliases = build_alias_map(
        pairs=[("automated pipeline", "semi automated pipeline", 0.94)],
        mention_counts={"automated pipeline": 100, "semi automated pipeline": 10},
        require_lexical_variant=False,
    )

    assert aliases == {"semi automated pipeline": "automated pipeline"}


def test_similar_pair_collapses_to_the_more_frequent_name() -> None:
    aliases = build_alias_map(
        pairs=[("large language models", "large language models llms", 0.97)],
        mention_counts={"large language models": 13602, "large language models llms": 3492},
    )

    assert aliases == {"large language models llms": "large language models"}


def test_canonical_concept_is_not_its_own_alias() -> None:
    aliases = build_alias_map(
        pairs=[("alpha", "alpha variant", 0.95)],
        mention_counts={"alpha": 100, "alpha variant": 10},
    )

    assert "alpha" not in aliases


def test_transitive_similarity_forms_one_cluster() -> None:
    # a~b and b~c, but a and c were never directly compared.
    aliases = build_alias_map(
        pairs=[("a", "b", 0.95), ("b", "c", 0.95)],
        mention_counts={"a": 50, "b": 30, "c": 10},
        require_lexical_variant=False,
    )

    assert aliases == {"b": "a", "c": "a"}


def test_separate_clusters_keep_separate_canonicals() -> None:
    aliases = build_alias_map(
        pairs=[("a", "b", 0.95), ("y", "z", 0.95)],
        mention_counts={"a": 50, "b": 30, "y": 20, "z": 10},
        require_lexical_variant=False,
    )

    assert aliases == {"b": "a", "z": "y"}


def test_concepts_with_no_similar_neighbour_are_absent() -> None:
    aliases = build_alias_map(
        pairs=[],
        mention_counts={"solo": 500},
    )

    assert aliases == {}


def test_ties_on_mention_count_break_deterministically() -> None:
    """Equal frequency must not make the canonical depend on dict ordering."""
    forward = build_alias_map(
        pairs=[("beta", "alpha", 0.99)],
        mention_counts={"beta": 10, "alpha": 10},
        require_lexical_variant=False,
    )
    reversed_ = build_alias_map(
        pairs=[("alpha", "beta", 0.99)],
        mention_counts={"alpha": 10, "beta": 10},
        require_lexical_variant=False,
    )

    assert forward == reversed_ == {"beta": "alpha"}


def test_unknown_concepts_count_as_zero_mentions() -> None:
    """A name absent from the counts must never outrank a known one."""
    aliases = build_alias_map(
        pairs=[("known", "unknown", 0.95)],
        mention_counts={"known": 5},
        require_lexical_variant=False,
    )

    assert aliases == {"unknown": "known"}


def test_larger_cluster_elects_the_single_most_frequent_member() -> None:
    aliases = build_alias_map(
        pairs=[("a", "b", 0.95), ("b", "c", 0.96), ("c", "d", 0.95)],
        mention_counts={"a": 10, "b": 90, "c": 20, "d": 5},
        require_lexical_variant=False,
    )

    assert aliases == {"a": "b", "c": "b", "d": "b"}
