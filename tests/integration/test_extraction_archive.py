"""Integration tests for the raw extraction archive.

Runs on plain postgres:16 — no Apache AGE, no pgvector. The archive is deliberately a
flat table so it stays testable on the existing harness.

Why this table exists: re-extracting the corpus costs 222.6 hours on local Ollama, and
`relation_builder.py` currently discards `result.datasets` entirely. Without an archive,
every future change to how extractions are modelled means paying that 9-day cost again.
Capturing the raw payload decouples *capture* from *modelling* — the LLM runs once.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import PaperExtraction
from app.graph.extraction_archive import save_extraction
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


async def _fetch(session: AsyncSession, arxiv_id: str) -> PaperExtraction | None:
    return (
        await session.execute(
            select(PaperExtraction).where(PaperExtraction.arxiv_id == arxiv_id)
        )
    ).scalar_one_or_none()


async def test_datasets_survive_the_round_trip(test_db: AsyncSession) -> None:
    """The whole point: datasets the graph throws away are preserved here."""
    await save_extraction(
        test_db,
        _result("p1", concepts=["Vision Transformers"], datasets=["ImageNet", "CIFAR-10"]),
        model="qwen3.5:27b",
    )
    await test_db.flush()

    row = await _fetch(test_db, "p1")
    assert row is not None
    assert row.payload["datasets"] == ["ImageNet", "CIFAR-10"]


async def test_all_three_fields_are_captured(test_db: AsyncSession) -> None:
    await save_extraction(
        test_db,
        _result("p1", concepts=["A"], methods=["B"], datasets=["C"]),
        model="m",
    )
    await test_db.flush()

    row = await _fetch(test_db, "p1")
    assert row is not None
    assert row.payload == {"concepts": ["A"], "methods": ["B"], "datasets": ["C"]}


async def test_model_name_is_recorded(test_db: AsyncSession) -> None:
    """Extractions from different models are not comparable; the archive must say
    which one produced each payload."""
    await save_extraction(test_db, _result("p1"), model="qwen3.5:27b")
    await test_db.flush()

    row = await _fetch(test_db, "p1")
    assert row is not None
    assert row.model == "qwen3.5:27b"


async def test_re_extracting_replaces_the_previous_payload(test_db: AsyncSession) -> None:
    """Re-extraction must be idempotent — the 9-day run has to be safe to resume."""
    await save_extraction(test_db, _result("p1", concepts=["Old"]), model="m1")
    await test_db.flush()
    await save_extraction(test_db, _result("p1", concepts=["New"]), model="m2")
    await test_db.flush()

    rows = (
        (
            await test_db.execute(
                select(PaperExtraction).where(PaperExtraction.arxiv_id == "p1")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].payload["concepts"] == ["New"]
    assert rows[0].model == "m2"


async def test_empty_extraction_is_still_recorded(test_db: AsyncSession) -> None:
    """A paper the model found nothing in is a real result, not a missing row — it is
    how we distinguish 'not yet processed' from 'processed, yielded nothing'."""
    await save_extraction(test_db, _result("p1"), model="m")
    await test_db.flush()

    row = await _fetch(test_db, "p1")
    assert row is not None
    assert row.payload == {"concepts": [], "methods": [], "datasets": []}


async def test_separate_papers_get_separate_rows(test_db: AsyncSession) -> None:
    await save_extraction(test_db, _result("p1", concepts=["A"]), model="m")
    await save_extraction(test_db, _result("p2", concepts=["B"]), model="m")
    await test_db.flush()

    rows = (await test_db.execute(select(PaperExtraction))).scalars().all()
    assert {r.arxiv_id for r in rows} == {"p1", "p2"}
