"""Unit tests for graph extractor base class and Ollama extractor."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.core.models import Paper
from app.graph.extractors.base import (
    BaseEntityExtractor,
    build_user_prompt,
    coerce_datasets,
    coerce_list,
)
from app.graph.extractors.ollama import OllamaExtractor
from app.graph.schemas import EntityExtractionResult


# ---------------------------------------------------------------------------
# Paper factory
# ---------------------------------------------------------------------------

def _paper(arxiv_id: str = "2401.00001") -> Paper:
    p = MagicMock(spec=Paper)
    p.arxiv_id = arxiv_id
    p.title = "Test Paper on Neural Networks"
    p.abstract = "We study neural networks and transformers for NLP tasks."
    return p


# ---------------------------------------------------------------------------
# build_user_prompt
# ---------------------------------------------------------------------------

def test_build_user_prompt_includes_title_and_abstract() -> None:
    p = _paper()
    prompt = build_user_prompt(p)
    assert "Test Paper on Neural Networks" in prompt
    assert "neural networks" in prompt


def test_build_user_prompt_keeps_a_typical_abstract_whole() -> None:
    """The old 800-char cut discarded the end of 93.9% of the corpus.

    Mean abstract length is 1,301 characters. Abstracts state contributions and
    evaluation last — "we evaluate on ImageNet, achieving..." — so cutting at 800
    removed precisely the datasets and results the extractor is asked to find.
    """
    p = _paper()
    p.abstract = "y" * 1301
    prompt = build_user_prompt(p)
    assert "y" * 1301 in prompt


def test_build_user_prompt_never_truncates_however_long() -> None:
    """There is no cap at all — the whole abstract goes to the model.

    Well beyond the corpus maximum of 4,003 characters, to pin the absence of a limit
    rather than a limit that happens to be generous.
    """
    p = _paper()
    p.abstract = "z" * 20_000
    prompt = build_user_prompt(p)
    assert "z" * 20_000 in prompt


def test_build_user_prompt_schema_example_carries_no_copyable_values() -> None:
    """The prompt must not hand the model a plausible-looking answer.

    The old template showed `["Concept One", "Concept Two"]`, and the model copied it
    verbatim whenever the abstract gave it nothing: `method one` is attached to 10,564
    papers in the live graph, `concept one` to 770. Anything that looks like content
    will eventually be returned as content.
    """
    prompt = build_user_prompt(_paper())
    for leaked in ("Concept One", "Concept Two", "Method One", "Dataset One"):
        assert leaked not in prompt


# ---------------------------------------------------------------------------
# Placeholder rejection
# ---------------------------------------------------------------------------

def test_parse_drops_schema_placeholder_values() -> None:
    """Defence in depth: the prompt no longer suggests these, but models still emit
    them, and 12,094 papers in the live graph prove it."""
    ex = _ConcreteExtractor()
    result = ex._parse(
        "2401.00001",
        '{"concepts": ["Concept One", "Graph Neural Networks", "concept two"],'
        ' "methods": ["Method One"], "datasets": ["Dataset One", "ImageNet"]}',
    )

    assert result.concepts == ["Graph Neural Networks"]
    assert result.methods == []
    assert result.datasets == ["ImageNet"]


def test_parse_keeps_real_concepts_that_resemble_placeholders() -> None:
    """`One-Shot Learning` and `Method Of Moments` are real. The filter must key on the
    exact placeholder forms, not on the words `one` or `method` appearing anywhere."""
    ex = _ConcreteExtractor()
    result = ex._parse(
        "2401.00001",
        '{"concepts": ["One-Shot Learning", "Method Of Moments", "Dataset Distillation"],'
        ' "methods": [], "datasets": []}',
    )

    assert result.concepts == [
        "One-Shot Learning",
        "Method Of Moments",
        "Dataset Distillation",
    ]


# ---------------------------------------------------------------------------
# Dataset description rejection
# ---------------------------------------------------------------------------

def test_parse_keeps_dataset_descriptions_for_the_archive() -> None:
    """`_parse` must NOT apply the dataset validator.

    `extraction_archive.save_extraction` stores `_parse` output, and its whole purpose is
    that "the corpus never has to be re-extracted twice" — 222.6 hours per run. Filtering
    here would be the one asymmetric operation in the pipeline: a deterministic filter
    can always be re-applied to an unfiltered archive, but nothing recovers a string the
    archive never recorded. Descriptions are dropped by `coerce_datasets` at the point
    something reads them instead.
    """
    ex = _ConcreteExtractor()
    result = ex._parse(
        "2401.00001",
        '{"concepts": [], "methods": [],'
        ' "datasets": ["Several Real-World Recommendation Datasets", "ImageNet"]}',
    )

    assert result.datasets == ["Several Real-World Recommendation Datasets", "ImageNet"]


def test_coerce_datasets_drops_descriptions_but_keeps_names() -> None:
    """The consumption-time filter. "Several Real-World Recommendation Datasets" was
    counted as a recovered dataset once; it names nothing."""
    assert coerce_datasets(
        ["Several Real-World Recommendation Datasets", "ImageNet",
         "real-world datasets", "CIFAR-10"]
    ) == ["ImageNet", "CIFAR-10"]


def test_coerce_datasets_still_drops_schema_placeholders() -> None:
    """It composes with `coerce_list` rather than replacing it."""
    assert coerce_datasets(["Dataset One", "SQuAD"]) == ["SQuAD"]


def test_coerce_list_does_not_apply_the_dataset_filter() -> None:
    """The validator is tuned for proper names, so it rejects strings that are perfectly
    good concepts. "Benchmark Datasets" is a real research topic and a useless dataset
    name, so only `coerce_datasets` may reject it."""
    assert coerce_list(["Benchmark Datasets", "Several Sampling Strategies"]) == [
        "Benchmark Datasets",
        "Several Sampling Strategies",
    ]


# ---------------------------------------------------------------------------
# coerce_list
# ---------------------------------------------------------------------------

def testcoerce_list_returns_list_of_strings() -> None:
    result = coerce_list(["Neural Networks", "Transformers"])
    assert result == ["Neural Networks", "Transformers"]


def testcoerce_list_non_list_returns_empty() -> None:
    assert coerce_list("not a list") == []
    assert coerce_list(None) == []
    assert coerce_list(42) == []


def testcoerce_list_filters_empty_values() -> None:
    result = coerce_list(["Valid", "", None, "Also valid"])
    assert "Valid" in result
    assert "Also valid" in result
    assert "" not in result


def testcoerce_list_strips_surrogates() -> None:
    # Surrogate chars (U+D800-U+DFFF) should be stripped
    result = coerce_list(["\ud83d\ude00valid"])  # surrogate + "valid"
    assert all(r.isascii() or r.isprintable() for r in result)


# ---------------------------------------------------------------------------
# BaseEntityExtractor._parse
# ---------------------------------------------------------------------------

class _ConcreteExtractor(BaseEntityExtractor):
    """Minimal concrete subclass for testing the base class methods."""

    async def extract(self, paper: Paper) -> EntityExtractionResult:
        return self._empty(paper.arxiv_id)

    async def extract_batch(self, papers):
        return {}


def test_parse_valid_json() -> None:
    extractor = _ConcreteExtractor()
    raw = json.dumps({
        "concepts": ["Attention", "Transformers"],
        "methods": ["Self-Attention"],
        "datasets": ["ImageNet"],
    })
    result = extractor._parse("2401.00001", raw)
    assert result.arxiv_id == "2401.00001"
    assert "Attention" in result.concepts
    assert "Self-Attention" in result.methods
    assert "ImageNet" in result.datasets


def test_parse_empty_string_returns_empty() -> None:
    extractor = _ConcreteExtractor()
    result = extractor._parse("2401.00001", "")
    assert result.concepts == []
    assert result.methods == []
    assert result.datasets == []


def test_parse_malformed_json_returns_empty() -> None:
    extractor = _ConcreteExtractor()
    result = extractor._parse("2401.00002", "{not valid json}")
    assert result.concepts == []


def test_parse_markdown_fenced_json() -> None:
    extractor = _ConcreteExtractor()
    raw = '```json\n{"concepts": ["GAN"], "methods": [], "datasets": []}\n```'
    result = extractor._parse("2401.00003", raw)
    assert "GAN" in result.concepts


def test_parse_think_block_stripped() -> None:
    extractor = _ConcreteExtractor()
    raw = '<think>reasoning here</think>{"concepts": ["LLM"], "methods": [], "datasets": []}'
    result = extractor._parse("2401.00004", raw)
    assert "LLM" in result.concepts


def test_parse_missing_keys_returns_empty_lists() -> None:
    extractor = _ConcreteExtractor()
    raw = json.dumps({"concepts": ["X"]})  # missing methods and datasets
    result = extractor._parse("2401.00005", raw)
    assert result.methods == []
    assert result.datasets == []


def test_empty_result() -> None:
    extractor = _ConcreteExtractor()
    result = extractor._empty("2401.99999")
    assert result.arxiv_id == "2401.99999"
    assert result.concepts == []
    assert result.methods == []
    assert result.datasets == []


# ---------------------------------------------------------------------------
# OllamaExtractor.extract
# ---------------------------------------------------------------------------

async def test_ollama_extract_success() -> None:
    extractor = OllamaExtractor(
        ollama_url="http://localhost:11434",
        model="qwen2.5",
        timeout=30,
    )
    paper = _paper()
    raw_json = json.dumps({
        "concepts": ["Neural Networks", "Deep Learning"],
        "methods": ["Backpropagation"],
        "datasets": [],
    })
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"response": raw_json}

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("app.graph.extractors.ollama.httpx.AsyncClient") as mock_cls:
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        result = await extractor.extract(paper)

    assert result.arxiv_id == "2401.00001"
    assert "Neural Networks" in result.concepts


async def test_ollama_extract_http_error_returns_empty() -> None:
    extractor = OllamaExtractor("http://localhost:11434", "qwen2.5", 30)
    paper = _paper()

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(side_effect=httpx.HTTPError("connection refused"))

    with patch("app.graph.extractors.ollama.httpx.AsyncClient") as mock_cls:
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        result = await extractor.extract(paper)

    assert result.concepts == []
    assert result.methods == []


async def test_ollama_extract_batch_returns_dict() -> None:
    extractor = OllamaExtractor("http://localhost:11434", "qwen2.5", 30)
    papers = [_paper("2401.00001"), _paper("2401.00002")]

    raw = json.dumps({"concepts": ["LLM"], "methods": [], "datasets": []})
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"response": raw}

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("app.graph.extractors.ollama.httpx.AsyncClient") as mock_cls:
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        results = await extractor.extract_batch(papers, concurrency=2)

    assert "2401.00001" in results
    assert "2401.00002" in results


async def test_ollama_extract_batch_empty_papers() -> None:
    extractor = OllamaExtractor("http://localhost:11434", "qwen2.5", 30)
    results = await extractor.extract_batch([], concurrency=1)
    assert results == {}
