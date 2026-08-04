"""Compare two extraction runs over the same papers (Track 6).

Pure counting and set logic, no I/O, so the numbers can be tested without Ollama or a
database. `scripts/measure_extraction_quality.py` supplies the runs.

The question these answer: the extraction prompt truncated abstracts at 800 characters,
cutting the end off 93.9% of the corpus. Is re-extracting 337,325 papers worth days of
machine time? That depends on how much the uncapped prompt actually recovers, which
nobody has measured.

Placeholders are counted *unfiltered* here on purpose. Production now drops schema
echoes silently in `coerce_list`; measurement needs to see how often the model emits
them, because that rate is what justifies keeping the filter. The same applies to
dataset descriptions dropped by `coerce_datasets`.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.graph.extractors.base import is_placeholder
from app.graph.schemas import EntityExtractionResult


@dataclass(frozen=True)
class FieldStats:
    """Counts for one extracted field (concepts, methods or datasets)."""

    total: int
    per_paper: float
    empty_papers: int
    placeholders: int


@dataclass(frozen=True)
class RunSummary:
    """What a single extraction run produced."""

    papers: int
    concepts: FieldStats
    methods: FieldStats
    datasets: FieldStats


@dataclass(frozen=True)
class Comparison:
    """Candidate run measured against a baseline run over the same papers."""

    papers_compared: int
    gained_concepts: int
    lost_concepts: int
    gained_per_paper: float
    gained_methods: int
    gained_datasets: int


def _key(value: str) -> str:
    """Match the normalisation the graph applies downstream.

    `normalize_concept_key` lowercases, so "Large Language Models" and "large language
    models" are the same concept. Treating a case difference as a gain would inflate
    the headline number the re-extraction decision rests on.
    """
    return value.strip().lower()


def _field_stats(per_paper_values: list[list[str]]) -> FieldStats:
    papers = len(per_paper_values)
    total = sum(len(values) for values in per_paper_values)
    return FieldStats(
        total=total,
        per_paper=total / papers if papers else 0.0,
        empty_papers=sum(1 for values in per_paper_values if not values),
        placeholders=sum(
            1 for values in per_paper_values for v in values if is_placeholder(v)
        ),
    )


def summarize(results: list[EntityExtractionResult]) -> RunSummary:
    """Aggregate one extraction run."""
    return RunSummary(
        papers=len(results),
        concepts=_field_stats([r.concepts for r in results]),
        methods=_field_stats([r.methods for r in results]),
        datasets=_field_stats([r.datasets for r in results]),
    )


def _gained(
    baseline: EntityExtractionResult,
    candidate: EntityExtractionResult,
    field: str,
) -> int:
    before = {_key(v) for v in getattr(baseline, field)}
    after = {_key(v) for v in getattr(candidate, field)}
    return len(after - before)


def compare(
    baseline: dict[str, EntityExtractionResult],
    candidate: dict[str, EntityExtractionResult],
) -> Comparison:
    """Measure what the candidate run found that the baseline missed, and vice versa.

    Only papers present in *both* runs are scored. A paper the candidate failed on
    entirely — a timeout, a malformed response — would otherwise register as total
    concept loss and understate the candidate.
    """
    shared = sorted(set(baseline) & set(candidate))
    papers = len(shared)

    gained_concepts = sum(_gained(baseline[k], candidate[k], "concepts") for k in shared)
    lost_concepts = sum(_gained(candidate[k], baseline[k], "concepts") for k in shared)

    return Comparison(
        papers_compared=papers,
        gained_concepts=gained_concepts,
        lost_concepts=lost_concepts,
        gained_per_paper=gained_concepts / papers if papers else 0.0,
        gained_methods=sum(_gained(baseline[k], candidate[k], "methods") for k in shared),
        gained_datasets=sum(
            _gained(baseline[k], candidate[k], "datasets") for k in shared
        ),
    )
