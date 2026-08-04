"""Base class and shared utilities for all entity extraction backends."""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod

from app.core.logger import get_logger
from app.core.models import Paper
from app.graph.extractors.dataset_validator import is_dataset_description
from app.graph.schemas import EntityExtractionResult

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Canonical extraction prompt (shared across all backends)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are a research paper analyzer. Extract key concepts, methods, and datasets. "
    "Always respond with valid JSON only. No prose, no markdown."
)

# The schema example must not contain anything the model could mistake for an answer.
# The old template offered `["Concept One", "Concept Two"]`, and models copied it
# verbatim whenever the abstract gave them nothing to say: `method one` is attached to
# 10,564 papers in the live graph. Angle-bracket descriptors read as metasyntax, and
# anything that leaks through anyway is caught by `is_placeholder` below.
_USER_TEMPLATE = """\
Extract from this paper:
Title: {title}
Abstract: {abstract}

Respond ONLY with this JSON (no other text):
{{
  "concepts": ["<research concept named in the paper>"],
  "methods": ["<technique or algorithm the paper uses>"],
  "datasets": ["<proper name of a dataset, copied exactly from the text>"]
}}

Rules:
- Title Case for concepts and methods
- Max: 8 concepts, 5 methods, 3 datasets
- Only explicitly mentioned items
- Empty list [] if none found
- Never echo the placeholder text above; omit the item instead

Datasets need a proper name. Copy it verbatim, keeping its original
capitalisation and punctuation: ImageNet, CIFAR-10, MS MARCO, SQuAD, WikiText-103.
A description is not a name. If the paper says only "real-world datasets",
"several public benchmarks", "large-scale interventional study data" or similar
without naming one, return [] for datasets."""


def strip_wrapping(raw_json: str) -> str:
    """Remove reasoning blocks and markdown fences a model may wrap its JSON in.

    Shared with `scripts/measure_extraction_quality.py`, which parses model output
    without the placeholder filter in order to count how often echoes occur. If that
    harness reimplemented this, the two would drift and the measurement would stop
    describing production.
    """
    text = raw_json.strip()

    # Strip <think>...</think> blocks (qwen3, deepseek-r1 reasoning models)
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()

    # Strip markdown fences if the model wrapped the JSON
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()

    return text


def build_user_prompt(paper: Paper) -> str:
    """Build the extraction prompt. The abstract is sent whole, never truncated.

    This previously cut at 800 characters, which discarded the end of 316,591 of
    337,325 abstracts — 93.9% of the corpus — and a passing test asserted that was
    correct. Abstracts state contributions and evaluation last ("we evaluate on
    ImageNet, achieving..."), so the cut removed precisely the datasets and results
    this prompt asks the model to find.

    There is deliberately no cap. The corpus mean is 1,301 characters and the longest
    abstract is 4,003 (~1k tokens), so any limit would only ever fire on the input most
    worth reading in full.
    """
    return _USER_TEMPLATE.format(
        title=paper.title,
        abstract=paper.abstract,
    )


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------

class BaseEntityExtractor(ABC):
    """ABC for LLM entity extraction backends."""

    @property
    def model(self) -> str:
        """Identifier of the backing model, recorded alongside archived extractions.

        Payloads from different models are not comparable — the `method one`
        contamination in 10,564 papers came from a model that is no longer configured —
        so the archive has to say which one produced each row.
        """
        return getattr(self, "_model", "unknown")

    @abstractmethod
    async def extract(self, paper: Paper) -> EntityExtractionResult:
        """Extract entities from a single paper."""
        ...

    @abstractmethod
    async def extract_batch(
        self, papers: list[Paper]
    ) -> dict[str, EntityExtractionResult]:
        """Extract entities from multiple papers efficiently.

        Returns a mapping of arxiv_id → EntityExtractionResult.
        For Ollama this uses asyncio.gather; for Anthropic it uses the Batch API.
        """
        ...

    # ------------------------------------------------------------------
    # Shared JSON parsing logic
    # ------------------------------------------------------------------

    def _parse(self, arxiv_id: str, raw_json: str) -> EntityExtractionResult:
        """Parse a raw JSON string from any backend into EntityExtractionResult.

        Handles:
        - Markdown-fenced responses (```json ... ```)
        - Empty strings
        - Valid JSON with missing keys (returns [] for each)
        """
        text = strip_wrapping(raw_json)

        if not text:
            return self._empty(arxiv_id)

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            log.warning(
                "entity_extractor_malformed_json",
                arxiv_id=arxiv_id,
                raw=raw_json[:200],
            )
            return self._empty(arxiv_id)

        return EntityExtractionResult(
            arxiv_id=arxiv_id,
            concepts=coerce_list(data.get("concepts")),
            methods=coerce_list(data.get("methods")),
            datasets=coerce_list(data.get("datasets")),
        )

    def _empty(self, arxiv_id: str) -> EntityExtractionResult:
        return EntityExtractionResult(arxiv_id=arxiv_id, concepts=[], methods=[], datasets=[])


# Values a model echoes from the prompt schema instead of answering. Anchored to the
# whole string so real concepts survive: "One-Shot Learning" and "Method Of Moments"
# do not match, while "Concept One" and "method two" do.
_PLACEHOLDER_RE = re.compile(
    r"^(?:concept|method|dataset|entity)\s+(?:one|two|three|four|five|\d+)$",
    re.IGNORECASE,
)


def is_placeholder(value: str) -> bool:
    """True for prompt-schema echoes, which are never legitimate extractions.

    Defence in depth. The template no longer offers copyable values, but models emit
    them regardless — 12,094 papers in the live graph are attached to `method one`,
    `concept one`, `concept two` or `dataset one`, and every one of those is an
    artifact of the prompt rather than a property of the paper.
    """
    stripped = value.strip()
    # The angle-bracket metasyntax itself, echoed verbatim.
    if stripped.startswith("<") and stripped.endswith(">"):
        return True
    return bool(_PLACEHOLDER_RE.match(stripped))


def coerce_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    # Strip surrogate characters — asyncpg rejects them as invalid UTF-8
    cleaned = (str(v).encode("utf-8", "ignore").decode("utf-8") for v in value if v)
    return [item for item in cleaned if not is_placeholder(item)]


def coerce_datasets(value: object) -> list[str]:
    """`coerce_list`, plus rejection of strings that describe rather than name.

    **Deliberately not called by `_parse`.** Extraction records what the model said;
    `extraction_archive.save_extraction` stores that verbatim so "the corpus never has
    to be re-extracted twice" at 222.6 hours a run. Filtering at parse would be the one
    asymmetric step in the pipeline — a deterministic filter can always be re-applied to
    an unfiltered archive, but nothing recovers a string the archive never recorded, and
    the false-reject rate of this very filter is unmeasurable once the evidence is gone.

    Call it where datasets are read: `scripts/measure_extraction_quality.py` today, and
    whatever builds `EVALUATES_ON` edges out of `paper_extractions` later.

    Datasets carry a constraint the other two fields do not — the value has to be a
    proper name, because a dataset is only useful downstream if it identifies one
    dataset. "Benchmark Datasets" is a legitimate concept and a useless dataset, which
    is why this is separate from `coerce_list` rather than folded into it.
    """
    return [item for item in coerce_list(value) if not is_dataset_description(item)]
