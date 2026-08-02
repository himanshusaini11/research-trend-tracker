"""Archive raw LLM extraction output so the corpus never has to be re-extracted twice.

Track 6 measured a +144% dataset recovery from removing the 800-character abstract cut,
and `relation_builder.py` discards `result.datasets` without ever reading it.
Re-extraction costs 222.6 hours, so an extraction that is modelled incompletely is nine
days spent to throw most of it away.

Writing the payload verbatim means the LLM runs once. Dataset edges, a mention-type
discriminator, or anything else can then be built by reading `paper_extractions` — a SQL
problem rather than a compute problem.
"""
from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import PaperExtraction
from app.graph.schemas import EntityExtractionResult


async def save_extraction(
    session: AsyncSession,
    result: EntityExtractionResult,
    model: str,
) -> None:
    """Upsert one paper's raw extraction payload.

    Idempotent by primary key: a re-extraction replaces the previous payload rather than
    accumulating rows, so the long run is safe to interrupt and resume. `extracted_at` is
    refreshed on conflict so the archive reflects when the *current* payload was
    produced, not the first attempt.

    Empty extractions are recorded too. A paper the model found nothing in is a real
    result, and storing it is what distinguishes "not yet processed" from "processed,
    yielded nothing" — a distinction the caller cannot otherwise make.
    """
    payload = {
        "concepts": list(result.concepts),
        "methods": list(result.methods),
        "datasets": list(result.datasets),
    }
    stmt = pg_insert(PaperExtraction).values(
        arxiv_id=result.arxiv_id,
        payload=payload,
        model=model,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["arxiv_id"],
            set_={
                "payload": stmt.excluded.payload,
                "model": stmt.excluded.model,
                "extracted_at": stmt.excluded.extracted_at,
            },
        )
    )
