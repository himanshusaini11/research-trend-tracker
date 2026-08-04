"""Reject dataset strings that describe a category instead of naming a dataset.

A measurement of the uncapped extraction prompt reported "+144% dataset recovery". The
metric counted strings, not names — the recovered items were paraphrases such as
"Several Real-World Recommendation Datasets". Corrected to +29% and retracted. The
prompt already tells the model to copy a proper name verbatim and return `[]` otherwise;
models comply inconsistently, so this is the deterministic backstop.

Deterministic on purpose. Asking an LLM whether a string is a dataset name would cost a
second inference per paper across 337,325 papers and would itself need validating.
Three rules over lowercased tokens, in order of how much of the corpus they catch:

  A. collective tail   — "... Datasets", "... Benchmarks", "... Data"
  B. leading vagueness — "Two ...", "Several ...", "Our ...", "Real-World ..."
  C. wholly generic    — every token is vocabulary that distinguishes nothing

The rules are tuned to prefer a false keep over a false reject: a junk name costs one
noisy row, whereas rejecting a real name silently deletes evidence. `the` and `a` are
therefore not quantifiers (rule B would otherwise reject "The Pile"), and singular
collective tails are kept ("Stanford Question Answering Dataset" is a real name).

Known limitation: a dataset whose real name opens with a quantifier — "Our World in
Data" is the only one encountered — is rejected by rule B. Accepted deliberately; such
names are vanishingly rare in this corpus relative to the descriptions rule B catches.
"""
from __future__ import annotations

# Plural and mass nouns that label a *category* of datasets. Singular forms are absent
# on purpose: "... Dataset", "... Benchmark" and "... Corpus" end real proper names.
_COLLECTIVE_TAILS = frozenset({
    "datasets", "benchmarks", "corpora", "corpuses", "data",
    "sets", "subsets", "splits", "collections", "suites",
    "tasks", "databases", "repositories", "sources",
})

# Words that never open a dataset's proper name. Articles are excluded — see module
# docstring — as is "one", which opens "One Billion Word Benchmark".
_LEADING_QUANTIFIERS = frozenset({
    "several", "some", "many", "multiple", "various", "numerous", "few", "most",
    "both", "all", "other", "another", "each", "every",
    "this", "these", "those", "our", "their", "its",
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "dozens", "hundreds", "thousands", "millions",
})

# Adjectives that announce a description before the noun does. Rule A misses
# "Real-World E-commerce Platforms" — `platforms` is no collective — and rule C misses
# it too, because `e-commerce` is a real word. The vagueness is entirely in the opening
# modifier. Kept narrow: "open" and "common" are excluded because "Open Images" and
# "Common Crawl" are real datasets.
_VAGUE_MODIFIERS = frozenset({
    "real-world", "realworld", "large-scale", "small-scale", "web-scale",
    "publicly", "synthetic", "simulated", "proprietary", "in-house",
    "custom", "internal", "private",
})

_LEADING_VAGUE = _LEADING_QUANTIFIERS | _VAGUE_MODIFIERS

# Vocabulary that carries no identifying information. A string composed entirely of it
# names nothing. Anything outside this set counts as distinctive, so a single real word
# ("crawl" in "Common Crawl") is enough to keep the string.
_GENERIC_WORDS = _COLLECTIVE_TAILS | _LEADING_VAGUE | frozenset({
    "a", "an", "the", "of", "on", "in", "from", "and", "or", "with", "for",
    "dataset", "benchmark", "corpus", "set", "subset", "split", "collection",
    "suite", "task", "database", "repository", "source",
    "real", "real-world", "realworld", "world", "large", "small", "scale",
    "large-scale", "small-scale", "web-scale",
    "public", "publicly", "available", "open", "standard", "synthetic", "simulated",
    "custom", "private", "internal", "proprietary", "existing", "additional",
    "different", "diverse", "common", "popular", "well-known", "widely", "used",
    "new", "own", "evaluation",
})

# Punctuation a model wraps around a value. Internal hyphens are preserved so
# "CIFAR-10" and "real-world" survive tokenisation intact.
_EDGE_PUNCTUATION = "\"'`.,;:!?()[]{}<>*_"


def _tokens(value: str) -> list[str]:
    """Lowercased words with surrounding punctuation removed."""
    return [
        token
        for raw in value.lower().split()
        if (token := raw.strip(_EDGE_PUNCTUATION))
    ]


def is_dataset_description(value: str) -> bool:
    """True when the string describes a category of datasets rather than naming one.

    Total: an empty or punctuation-only string is a description, so callers never have
    to pre-check. Mirrors `is_placeholder` — True means drop the value.
    """
    tokens = _tokens(value)
    if not tokens:
        return True

    if tokens[-1] in _COLLECTIVE_TAILS:
        return True

    if tokens[0] in _LEADING_VAGUE:
        return True

    return all(token in _GENERIC_WORDS for token in tokens)
