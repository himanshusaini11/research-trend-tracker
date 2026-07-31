"""Unit tests for extraction A/B comparison metrics.

Pure set and count logic, so no Ollama and no database. The harness that feeds these
functions lives in `scripts/measure_extraction_quality.py`.
"""
from __future__ import annotations

from app.graph.extraction_metrics import compare, summarize
from app.graph.schemas import EntityExtractionResult


def _result(
    arxiv_id: str = "2401.00001",
    concepts: list[str] | None = None,
    methods: list[str] | None = None,
    datasets: list[str] | None = None,
) -> EntityExtractionResult:
    return EntityExtractionResult(
        arxiv_id=arxiv_id,
        concepts=concepts if concepts is not None else [],
        methods=methods if methods is not None else [],
        datasets=datasets if datasets is not None else [],
    )


# ---------------------------------------------------------------------------
# summarize
# ---------------------------------------------------------------------------


def test_summarize_counts_items_and_papers() -> None:
    summary = summarize(
        [
            _result("a", concepts=["Graph Neural Networks", "Attention"]),
            _result("b", concepts=["Diffusion Models"]),
        ]
    )

    assert summary.papers == 2
    assert summary.concepts.total == 3
    assert summary.concepts.per_paper == 1.5


def test_summarize_counts_papers_yielding_nothing() -> None:
    """A paper the extractor found nothing in is the failure mode truncation causes."""
    summary = summarize([_result("a", concepts=["Attention"]), _result("b")])

    assert summary.concepts.empty_papers == 1


def test_summarize_counts_placeholder_echoes() -> None:
    """Measured unfiltered — the point is to quantify how often the model echoes the
    schema, which the production parser now silently drops."""
    summary = summarize(
        [
            _result("a", concepts=["Concept One", "Real Concept"], methods=["Method One"]),
            _result("b", concepts=["concept two"]),
        ]
    )

    assert summary.concepts.placeholders == 2
    assert summary.methods.placeholders == 1


def test_summarize_of_nothing_does_not_divide_by_zero() -> None:
    summary = summarize([])

    assert summary.papers == 0
    assert summary.concepts.per_paper == 0.0


def test_summarize_tracks_methods_and_datasets_separately() -> None:
    summary = summarize([_result("a", methods=["Backpropagation"], datasets=["ImageNet"])])

    assert summary.methods.total == 1
    assert summary.datasets.total == 1
    assert summary.concepts.total == 0


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------


def test_compare_reports_concepts_found_only_by_the_candidate() -> None:
    """The headline number: what the uncapped prompt recovers that the capped one lost."""
    comparison = compare(
        baseline={"a": _result("a", concepts=["Attention"])},
        candidate={"a": _result("a", concepts=["Attention", "ImageNet Evaluation"])},
    )

    assert comparison.gained_concepts == 1
    assert comparison.lost_concepts == 0


def test_compare_reports_concepts_the_candidate_dropped() -> None:
    comparison = compare(
        baseline={"a": _result("a", concepts=["Attention", "Transformers"])},
        candidate={"a": _result("a", concepts=["Attention"])},
    )

    assert comparison.lost_concepts == 1
    assert comparison.gained_concepts == 0


def test_compare_matches_concepts_case_insensitively() -> None:
    """`normalize_concept_key` lowercases downstream, so a case difference is not a
    gain — counting it as one would inflate the result."""
    comparison = compare(
        baseline={"a": _result("a", concepts=["Large Language Models"])},
        candidate={"a": _result("a", concepts=["large language models"])},
    )

    assert comparison.gained_concepts == 0
    assert comparison.lost_concepts == 0


def test_compare_only_considers_papers_present_in_both_runs() -> None:
    """A paper the candidate failed on must not be scored as total concept loss."""
    comparison = compare(
        baseline={"a": _result("a", concepts=["X"]), "b": _result("b", concepts=["Y"])},
        candidate={"a": _result("a", concepts=["X"])},
    )

    assert comparison.papers_compared == 1
    assert comparison.lost_concepts == 0


def test_compare_computes_mean_gain_per_paper() -> None:
    comparison = compare(
        baseline={"a": _result("a", concepts=["X"]), "b": _result("b", concepts=["Y"])},
        candidate={
            "a": _result("a", concepts=["X", "P", "Q"]),
            "b": _result("b", concepts=["Y"]),
        },
    )

    assert comparison.papers_compared == 2
    assert comparison.gained_concepts == 2
    assert comparison.gained_per_paper == 1.0


def test_compare_of_identical_runs_shows_no_change() -> None:
    run = {"a": _result("a", concepts=["X"], methods=["M"], datasets=["D"])}

    comparison = compare(baseline=run, candidate=run)

    assert comparison.gained_concepts == 0
    assert comparison.lost_concepts == 0
    assert comparison.gained_datasets == 0


def test_compare_tracks_dataset_recovery() -> None:
    """Truncation theory predicts datasets suffer most — they are named last."""
    comparison = compare(
        baseline={"a": _result("a", datasets=[])},
        candidate={"a": _result("a", datasets=["ImageNet", "CIFAR-10"])},
    )

    assert comparison.gained_datasets == 2
