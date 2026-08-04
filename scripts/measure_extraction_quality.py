#!/usr/bin/env python
"""A/B the extraction prompt: capped-800 baseline vs uncapped candidate (Track 6).

Answers one question — is re-extracting 337,325 papers worth days of machine time?
The old prompt truncated abstracts at 800 characters, cutting the end off 93.9% of the
corpus, and offered `["Concept One", "Concept Two"]` as its schema example, which models
copied verbatim. Whether fixing that recovers much is unmeasured, and this measures it.

**This script never writes to the database.** It issues SELECTs only, never calls
commit(), and holds both extraction runs in memory. Re-running it changes nothing in
`papers`, `concept_mentions` or the AGE graph — the corpus is read, not reprocessed.

Both arms run against the same local Ollama model in the same session, so the prompt is
the only variable. Comparing against stored extractions instead would confound the
result with months-old model versions and settings.

    uv run python scripts/measure_extraction_quality.py --sample 300
    uv run python scripts/measure_extraction_quality.py --sample 50 --concurrency 8
    uv run python scripts/measure_extraction_quality.py --sample 300 --out report.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.graph.extraction_metrics import compare, summarize  # noqa: E402
from app.graph.extractors.base import build_user_prompt, strip_wrapping  # noqa: E402
from app.graph.extractors.dataset_validator import (  # noqa: E402
    is_dataset_description,
)
from app.graph.schemas import EntityExtractionResult  # noqa: E402

# Total papers in the corpus, used to extrapolate a full re-extraction estimate.
_CORPUS_SIZE = 337_325

# The prompt exactly as it stood before Track 6, reproduced here as the measurement
# baseline. Do NOT "fix" these placeholders — they are the defect under test.
_LEGACY_ABSTRACT_CAP = 800
_LEGACY_TEMPLATE = """\
Extract from this paper:
Title: {title}
Abstract: {abstract}

Respond ONLY with this JSON (no other text):
{{
  "concepts": ["Concept One", "Concept Two"],
  "methods": ["Method One"],
  "datasets": ["Dataset One"]
}}

Rules:
- Title Case for all items
- Max: 8 concepts, 5 methods, 3 datasets
- Only explicitly mentioned items
- Empty list [] if none found"""

_SAMPLE_SQL = """
SELECT arxiv_id, title, abstract
FROM papers
WHERE abstract IS NOT NULL AND length(abstract) > 0
ORDER BY random()
LIMIT :n
"""


def _legacy_prompt(paper: SimpleNamespace) -> str:
    return _LEGACY_TEMPLATE.format(
        title=paper.title,
        abstract=paper.abstract[:_LEGACY_ABSTRACT_CAP],
    )


def _parse_unfiltered(arxiv_id: str, raw: str) -> EntityExtractionResult | None:
    """Parse model output *without* dropping placeholders.

    Production filters schema echoes in `coerce_list`; measuring their rate requires
    seeing them. Returns None when the response is not usable JSON, so malformed
    responses are counted rather than silently becoming empty extractions.
    """
    body = strip_wrapping(raw)
    if not body:
        return None
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    def items(key: str) -> list[str]:
        value = data.get(key)
        if not isinstance(value, list):
            return []
        return [str(v) for v in value if v]

    return EntityExtractionResult(
        arxiv_id=arxiv_id,
        concepts=items("concepts"),
        methods=items("methods"),
        datasets=items("datasets"),
    )


async def _run_arm(
    papers: list[SimpleNamespace],
    prompt_for: object,
    concurrency: int,
    label: str,
) -> tuple[dict[str, EntityExtractionResult], int, float]:
    """Run one arm of the A/B. Returns (results, malformed_count, elapsed_seconds).

    Mirrors `OllamaExtractor.extract` exactly — same endpoint, same payload keys,
    same `think: false` — so the measurement describes production behaviour.
    """
    url = settings.ollama_url.rstrip("/") + "/api/generate"
    model = settings.ollama_extraction_model
    semaphore = asyncio.Semaphore(concurrency)
    malformed = 0
    results: dict[str, EntityExtractionResult] = {}
    done = 0

    async with httpx.AsyncClient(timeout=settings.ollama_request_timeout_seconds) as client:

        async def _one(paper: SimpleNamespace) -> None:
            nonlocal malformed, done
            async with semaphore:
                try:
                    resp = await client.post(
                        url,
                        json={
                            "model": model,
                            "prompt": prompt_for(paper),
                            "stream": False,
                            "think": False,
                        },
                    )
                    resp.raise_for_status()
                    raw = resp.json().get("response", "")
                except httpx.HTTPError:
                    malformed += 1
                    return
                parsed = _parse_unfiltered(paper.arxiv_id, raw)
                if parsed is None:
                    malformed += 1
                else:
                    results[paper.arxiv_id] = parsed
                done += 1
                if done % 25 == 0:
                    print(f"      {label}: {done}/{len(papers)}", flush=True)

        started = time.perf_counter()
        await asyncio.gather(*[_one(p) for p in papers])
        elapsed = time.perf_counter() - started

    return results, malformed, elapsed


def _fmt_stats(name: str, stats: object) -> str:
    s = asdict(stats)  # type: ignore[call-overload]
    return (
        f"  {name:<10} total={s['total']:<6} per_paper={s['per_paper']:.2f}"
        f"  empty_papers={s['empty_papers']:<4} placeholders={s['placeholders']}"
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=300, help="Papers to test (default 300)")
    parser.add_argument("--concurrency", type=int, default=4, help="Parallel Ollama calls")
    parser.add_argument("--out", type=str, default=None, help="Optional JSON report path")
    parser.add_argument(
        "--null-test",
        action="store_true",
        help="A/A control: run the candidate prompt in BOTH arms to measure the noise "
        "floor. Any gained/lost counts it reports are pure model nondeterminism.",
    )
    args = parser.parse_args()

    print(f"Sampling {args.sample} papers (read-only)…")
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(text(_SAMPLE_SQL).bindparams(n=args.sample))
        ).all()
    papers = [
        SimpleNamespace(arxiv_id=r[0], title=r[1], abstract=r[2]) for r in rows
    ]
    truncated = sum(1 for p in papers if len(p.abstract) > _LEGACY_ABSTRACT_CAP)
    print(
        f"  {len(papers)} papers; {truncated} ({100 * truncated / max(len(papers), 1):.1f}%)"
        f" exceed the old {_LEGACY_ABSTRACT_CAP}-char cap"
    )

    # In null-test mode both arms run the candidate prompt. Neither this harness nor
    # the production extractor pins temperature, so the gained/lost counts that come
    # back are exactly the run-to-run noise the real pipeline lives with.
    baseline_fn = build_user_prompt if args.null_test else _legacy_prompt
    baseline_desc = (
        "SAME prompt as candidate — A/A noise floor"
        if args.null_test
        else f"capped at {_LEGACY_ABSTRACT_CAP}, old schema example"
    )

    print(f"\n[1/2] baseline — {baseline_desc}…")
    base_results, base_bad, base_time = await _run_arm(
        papers, baseline_fn, args.concurrency, "baseline"
    )
    print(f"      {len(base_results)} ok, {base_bad} unusable, {base_time:.1f}s")

    print("\n[2/2] candidate — full abstract, metasyntax schema example…")
    cand_results, cand_bad, cand_time = await _run_arm(
        papers, build_user_prompt, args.concurrency, "candidate"
    )
    print(f"      {len(cand_results)} ok, {cand_bad} unusable, {cand_time:.1f}s")

    base_summary = summarize(list(base_results.values()))
    cand_summary = summarize(list(cand_results.values()))
    delta = compare(baseline=base_results, candidate=cand_results)

    print("\n" + "=" * 72)
    if args.null_test:
        print("A/A CONTROL — both arms ran the same prompt.")
        print("Everything below is noise. Compare it against the real A/B deltas:")
        print("a difference that does not clearly exceed these counts is not a finding.\n")
    print("BASELINE" if args.null_test else "BASELINE (capped 800)")
    for field in ("concepts", "methods", "datasets"):
        print(_fmt_stats(field, getattr(base_summary, field)))
    print("\nCANDIDATE (uncapped)")
    for field in ("concepts", "methods", "datasets"):
        print(_fmt_stats(field, getattr(cand_summary, field)))

    print(f"\nDELTA over {delta.papers_compared} papers extracted by both")
    print(f"  concepts gained : {delta.gained_concepts}  ({delta.gained_per_paper:.2f}/paper)")
    print(f"  concepts lost   : {delta.lost_concepts}")
    print(f"  methods gained  : {delta.gained_methods}")
    print(f"  datasets gained : {delta.gained_datasets}")

    # Counts are what hid the dataset defect: the capped prompt scored 0.41/paper and
    # the uncapped one 1.00, which looked like recovery until the strings turned out to
    # be paraphrases like "Several Real-World Recommendation Datasets". Print them, and
    # mark the ones production now drops — this arm parses unfiltered, so a `gained
    # datasets` figure that is mostly REJECT rows is the same mistake being made again.
    for label, results in (("BASELINE", base_results), ("CANDIDATE", cand_results)):
        values = [d for r in results.values() for d in r.datasets]
        rejected = sum(1 for v in values if is_dataset_description(v))
        print(
            f"\n{label} dataset strings ({len(values)} total, "
            f"{rejected} description-shaped, showing up to 25):"
        )
        for value in values[:25]:
            mark = "REJECT" if is_dataset_description(value) else "  keep"
            print(f"    {mark}  {value}")

    per_paper = cand_time / max(len(papers), 1)
    hours = _CORPUS_SIZE * per_paper / 3600
    print(
        f"\nTHROUGHPUT  {per_paper:.2f}s/paper at concurrency={args.concurrency}"
        f"  →  full re-extraction of {_CORPUS_SIZE:,} papers ≈ {hours:.1f}h"
    )
    print("=" * 72)

    if args.out:
        payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "sample": len(papers),
            "concurrency": args.concurrency,
            "model": settings.ollama_extraction_model,
            "baseline": asdict(base_summary),
            "candidate": asdict(cand_summary),
            "delta": asdict(delta),
            "seconds_per_paper": per_paper,
            "projected_full_run_hours": hours,
        }
        Path(args.out).write_text(json.dumps(payload, indent=2))
        print(f"Report written to {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
