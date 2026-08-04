"""Unit tests for the deterministic dataset-name validator.

The measurement that motivated this reported a "+144% dataset recovery" from the
uncapped prompt. The figure counted strings, not names: the recovered items were
paraphrases like "Several Real-World Recommendation Datasets". Corrected to +29% and
retracted. This validator is the deterministic filter that stops description-shaped
strings from being counted or stored as datasets in the first place — no LLM involved,
so it costs nothing to run on every extraction.
"""
from __future__ import annotations

import pytest

from app.graph.extractors.dataset_validator import is_dataset_description


# ---------------------------------------------------------------------------
# The strings that caused the retraction
# ---------------------------------------------------------------------------

def test_rejects_the_string_that_caused_the_retraction() -> None:
    """This exact value was counted as a recovered dataset. It names nothing."""
    assert is_dataset_description("Several Real-World Recommendation Datasets") is True


@pytest.mark.parametrize(
    "value",
    [
        "real-world datasets",
        "several public benchmarks",
        "large-scale interventional study data",
    ],
)
def test_rejects_the_non_names_the_prompt_warns_against(value: str) -> None:
    """The prompt names these three as things to return [] for. Models return them anyway."""
    assert is_dataset_description(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "Small Scale Publicly Available Databases",
        "Large Scale Interventional Study Data",
        "Real-World E-commerce Platforms",
        "Several Real-World Recommendation Datasets",
    ],
)
def test_rejects_every_dataset_string_in_the_extraction_archive(value: str) -> None:
    """The four strings `paper_extractions` actually holds, from a real gemma4:e4b run.
    Not one of them names a dataset, which is the failure rate this filter exists for.

    "Real-World E-commerce Platforms" is why rule B covers vague *modifiers* and not
    just quantifiers: `platforms` is no collective, `e-commerce` is distinctive, so
    rules A and C both let it through on the strength of one real word.
    """
    assert is_dataset_description(value) is True


# ---------------------------------------------------------------------------
# Rule A — collective tail
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    [
        "Recommendation Datasets",
        "Standard Vision Benchmarks",
        "Newswire Corpora",
        "Downstream Tasks",
        "Clinical Trial Data",
    ],
)
def test_rejects_a_plural_or_mass_collective_tail(value: str) -> None:
    """A name identifies one thing. A plural collective describes a category of them."""
    assert is_dataset_description(value) is True


@pytest.mark.parametrize(
    "value",
    ["Stanford Question Answering Dataset", "GLUE Benchmark", "Penn Treebank Corpus"],
)
def test_keeps_a_singular_collective_tail(value: str) -> None:
    """Real datasets are routinely named "<Proper Noun> Dataset". Only the plural is a
    category label, so the tail rule must not fire on the singular."""
    assert is_dataset_description(value) is False


# ---------------------------------------------------------------------------
# Rule B — leading quantifier
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    [
        "Two Real-World Networks",
        "Three UCI Repositories",
        "Various Medical Images",
        "Our Internal Collection",
        "This Evaluation Suite",
    ],
)
def test_rejects_a_leading_quantifier(value: str) -> None:
    """Catches descriptions whose tail noun is specific enough to survive rule A.
    No dataset's proper name begins with a count or a demonstrative."""
    assert is_dataset_description(value) is True


@pytest.mark.parametrize("value", ["The Pile", "A2D2", "An-Nahar Corpus"])
def test_keeps_names_beginning_with_an_article(value: str) -> None:
    """`the` and `a` are excluded from the quantifier set on purpose — "The Pile" is a
    real 825 GB corpus, and rejecting it would cost more than the vague strings the rule
    is there to catch. Generic article phrases are handled by rule C instead."""
    assert is_dataset_description(value) is False


# ---------------------------------------------------------------------------
# Rule C — entirely generic vocabulary
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    ["The Dataset", "Publicly Available Data", "A Large-Scale Benchmark", "the corpus"],
)
def test_rejects_a_string_made_only_of_generic_words(value: str) -> None:
    """Nothing in these strings distinguishes one dataset from another."""
    assert is_dataset_description(value) is True


@pytest.mark.parametrize("value", ["Common Crawl", "Open Images", "Common Voice"])
def test_keeps_a_generic_modifier_attached_to_a_distinctive_word(value: str) -> None:
    """`common` and `open` are generic; `crawl`, `images` and `voice` are not. One
    distinctive token is enough to make the string a name."""
    assert is_dataset_description(value) is False


# ---------------------------------------------------------------------------
# Real dataset names must survive
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    ["ImageNet", "CIFAR-10", "MS MARCO", "SQuAD", "WikiText-103", "MIMIC-III", "Multi30K"],
)
def test_keeps_the_dataset_names_the_prompt_holds_up_as_examples(value: str) -> None:
    assert is_dataset_description(value) is False


# ---------------------------------------------------------------------------
# Input handling
# ---------------------------------------------------------------------------

def test_is_case_insensitive() -> None:
    """The model is told to copy verbatim and Title Cases anyway, so casing carries no
    signal about whether a string is a name."""
    assert is_dataset_description("SEVERAL PUBLIC BENCHMARKS") is True
    assert is_dataset_description("several public benchmarks") is True


def test_ignores_surrounding_whitespace_and_trailing_punctuation() -> None:
    assert is_dataset_description("  several public benchmarks.  ") is True
    assert is_dataset_description(' "ImageNet" ') is False


def test_treats_an_empty_string_as_not_a_name() -> None:
    """Total function: callers must never have to pre-check."""
    assert is_dataset_description("") is True
    assert is_dataset_description("   ") is True
