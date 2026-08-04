"""Graph router — exposes graph analysis signals and prediction reports via REST."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db, get_rate_limiter
from app.core.config import settings
from app.core.logger import get_logger
from app.core.models import (
    ConceptCooccurrence,
    Paper,
    PredictionReportRow,
    SimulationResultRow,
)
from app.core.rate_limiter import RateLimiter
from app.graph.bridge_node_detector import _strip_agtype
from app.graph.graph_analyzer import GraphAnalyzer
from app.graph.prediction_synthesizer import PredictionSynthesizer
from app.graph.report_archive import ReportArchive
from app.graph.schemas import ArchivedReport, ConceptSignal, PredictionReport, SimulationRequest
from app.services import rag
from app.services.rag import PaperResult

log = get_logger(__name__)

router = APIRouter(tags=["graph"])


class GenerateRequest(BaseModel):
    topic_context: str = "AI/ML research"


class GenerateResponse(BaseModel):
    id: str
    report: PredictionReport
    sources: list[PaperResult] = []


# Prompt-schema echoes the extractor used to emit — "concept one", "method two". They are
# filtered at parse time now (`is_placeholder` in graph/extractors/base.py), but 12,051
# mentions of them survive in historical data, and because they co-occur with each other
# constantly they produced the single heaviest edge in the corpus at weight 603. Anchored
# to the whole string so "One-Shot Learning" and "Method Of Moments" are unaffected.
#
# Kept deliberately in sync with `_PLACEHOLDER_RE`; this is the read-path half of it.
_PLACEHOLDER_SQL = r"^(concept|method|dataset|entity) (one|two|three|four|five|[0-9]+)$"


class ConceptCategory(BaseModel):
    """A concept and the arXiv field that mentions it most."""

    concept: str
    category: str


class ConceptEdge(BaseModel):
    """One weighted co-occurrence edge, named for what D3 expects on the client."""

    source: str
    target: str
    weight: int


class GraphStats(BaseModel):
    papers_processed: int
    last_run: str | None
    total_papers: int
    concept_count: int
    edge_count: int
    """Live edges only. See `_LIVE_EDGE_COUNT_CYPHER` for what is excluded."""
    date_range_start: str | None
    date_range_end: str | None


# CO_OCCURS_WITH is excluded deliberately. It holds 7.18M of the graph's ~9.6M edges,
# and every one of them is untrustworthy: the label is deprecated (CLAUDE.md §14),
# covers only papers up to 2024-12-31 — 43% of the corpus — carries no weights, and
# multiplied on re-runs because the old per-paper builder was not idempotent. Counting
# it made the frontend header claim ~9.6M edges while the same page reported the honest
# 713,680 co-occurrence figure ten lines below. Live co-occurrence now lives in the
# relational `concept_cooccurrence` table, not in AGE.
#
# Written as an exclusion rather than a MENTIONS/USES_METHOD allowlist so that a new
# edge type — EVALUATES_ON is the next one planned — is counted the day it is created
# instead of being silently omitted until someone remembers this query exists.
_LIVE_EDGE_COUNT_CYPHER = (
    "SELECT * FROM cypher('research_graph', $$ "
    "MATCH ()-[e]->() WHERE type(e) <> 'CO_OCCURS_WITH' RETURN count(e) "
    "$$) AS (cnt agtype)"
)


@router.get("/top-concepts", response_model=list[ConceptSignal])
async def top_concepts(
    paper_from: str | None = Query(default=None, description="ISO date — filter to papers published on or after this date"),
    paper_to:   str | None = Query(default=None, description="ISO date — filter to papers published before this date"),
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[ConceptSignal]:
    """Return top concepts ranked by composite_score (centrality + velocity).

    When paper_from / paper_to are provided, results are scoped to concepts
    extracted from papers in that date range (e.g. to compare model quality).
    """
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    analyzer = GraphAnalyzer(
        top_n=settings.graph_top_n_concepts,
        k_samples=settings.graph_centrality_k_samples,
    )

    if paper_from and paper_to:
        return await analyzer.read_signals_for_date_range(db, paper_from, paper_to)

    return await analyzer.read_signals(db)


@router.get("/concepts", response_model=list[ConceptSignal])
async def get_concepts_page(
    limit:  Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)]          = 0,
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[ConceptSignal]:
    """Paginated concept list ranked by composite_score — for incremental graph loading.

    Use offset to fetch only the delta when the user expands the node count slider.
    """
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    analyzer = GraphAnalyzer(
        top_n=settings.graph_top_n_concepts,
        k_samples=settings.graph_centrality_k_samples,
    )
    return await analyzer.read_signals_page(db, limit=limit, offset=offset)


@router.get("/edges", response_model=list[ConceptEdge])
async def get_concept_edges(
    limit:      Annotated[int, Query(ge=1, le=2000)] = 300,
    min_weight: Annotated[int, Query(ge=1)]          = 2,
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[ConceptEdge]:
    """Real weighted co-occurrence edges, strongest first.

    The frontend previously derived edges by intersecting the *words* of two concept
    names, so "Large Language Models" linked to "Language Modeling" purely because both
    contain "Language". This serves the actual `concept_cooccurrence` table instead —
    two concepts are joined here because the same papers mentioned both, and `weight`
    is how many did.

    `min_weight` defaults to 2 deliberately: weight 1 means a single shared paper, which
    across 713,680 rows is overwhelmingly coincidence rather than structure.
    """
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    stmt = (
        select(
            ConceptCooccurrence.concept_a,
            ConceptCooccurrence.concept_b,
            ConceptCooccurrence.weight,
        )
        .where(
            ConceptCooccurrence.weight >= min_weight,
            ~ConceptCooccurrence.concept_a.op("~*")(_PLACEHOLDER_SQL),
            ~ConceptCooccurrence.concept_b.op("~*")(_PLACEHOLDER_SQL),
        )
        .order_by(ConceptCooccurrence.weight.desc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [ConceptEdge(source=a, target=b, weight=w) for a, b, w in rows]


# Scoped to `velocity_scores` on purpose: those are exactly the concepts the graph draws.
# Ranking independently by mention count instead covered a different set, so most visible
# nodes fell through to the grey fallback.
#
# `lower(concept_name)` bridges a casing split — velocity_scores holds display names in
# Title Case ("Large Language Models"), concept_mentions holds normalised lowercase keys.
_CONCEPT_CATEGORY_SQL = """
WITH scored AS (
    SELECT DISTINCT lower(concept_name) AS concept_key
    FROM velocity_scores
    ORDER BY concept_key
    LIMIT :limit
)
SELECT s.concept_key, x.cat
FROM scored s
JOIN LATERAL (
    SELECT c.cat
    FROM concept_mentions cm
    JOIN papers p ON p.arxiv_id = cm.arxiv_id
    CROSS JOIN LATERAL unnest(p.categories) AS c(cat)
    WHERE cm.concept_key = s.concept_key
    GROUP BY c.cat
    ORDER BY count(*) DESC, c.cat
    LIMIT 1
) x ON TRUE
"""


@router.get("/concept-categories", response_model=list[ConceptCategory])
async def get_concept_categories(
    limit: Annotated[int, Query(ge=1, le=1000)] = 400,
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[ConceptCategory]:
    """Modal arXiv category per concept, for colouring graph nodes by field.

    The graph has no entity types — every node is a concept, and `concept_mentions` does
    not yet separate concepts from methods. arXiv category is the one real taxonomy the
    corpus already carries, so a node is coloured by the field that mentions it most:
    cs.LG, cs.CV, cs.CL and so on.

    Ties break alphabetically so the colouring is stable between runs rather than
    flickering when two fields mention a concept equally often.
    """
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    rows = (
        await db.execute(text(_CONCEPT_CATEGORY_SQL).bindparams(limit=limit))
    ).all()
    return [ConceptCategory(concept=k, category=c) for k, c in rows]


@router.get("/stats", response_model=GraphStats)
async def graph_stats(
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> GraphStats:
    """Return graph-level stats: papers processed, last pipeline run, and live corpus totals."""
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    papers_processed: int = (
        await db.scalar(
            select(func.count()).select_from(Paper).where(Paper.graph_processed_at.is_not(None))
        )
    ) or 0

    last_run_dt = await db.scalar(
        select(PredictionReportRow.generated_at).order_by(PredictionReportRow.generated_at.desc()).limit(1)
    )
    last_run = last_run_dt.isoformat() if last_run_dt else None

    total_papers: int = (await db.scalar(select(func.count()).select_from(Paper))) or 0

    date_min, date_max = (
        await db.execute(select(func.min(Paper.published_at), func.max(Paper.published_at)))
    ).one()
    date_range_start = date_min.isoformat() if date_min else None
    date_range_end = date_max.isoformat() if date_max else None

    # AGE may not be installed/graph not yet created (e.g. fresh deploy before
    # the first graph pipeline run, or a plain-Postgres test fixture) — degrade
    # to 0 rather than 500ing the whole endpoint, same fallback pattern used
    # in app/simulation/grounding.py for AGE-dependent reads.
    concept_count = 0
    edge_count = 0
    try:
        conn = await db.connection()
        await conn.exec_driver_sql("LOAD 'age'")
        await conn.exec_driver_sql('SET search_path = ag_catalog, "$user", public')

        concept_row = (
            await conn.exec_driver_sql(
                "SELECT * FROM cypher('research_graph', $$ "
                "MATCH (c:Concept) RETURN count(c) "
                "$$) AS (cnt agtype)"
            )
        ).first()
        concept_count = int(_strip_agtype(str(concept_row[0]))) if concept_row else 0

        edge_row = (await conn.exec_driver_sql(_LIVE_EDGE_COUNT_CYPHER)).first()
        edge_count = int(_strip_agtype(str(edge_row[0]))) if edge_row else 0
    except Exception as exc:
        log.warning("graph_stats_age_unavailable", error=str(exc))

    return GraphStats(
        papers_processed=papers_processed,
        last_run=last_run,
        total_papers=total_papers,
        concept_count=concept_count,
        edge_count=edge_count,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )


@router.get("/predictions/latest", response_model=list[ArchivedReport])
async def get_latest_predictions(
    topic_context: str = "AI/ML research",
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[ArchivedReport]:
    """Return the most recent archived prediction reports for a topic."""
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    archive = ReportArchive()
    return await archive.get_latest(db, topic_context=topic_context, limit=limit)


@router.post("/predictions/generate", response_model=GenerateResponse)
async def generate_prediction(
    body: GenerateRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> GenerateResponse:
    """On-demand prediction synthesis from the current graph state."""
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    analyzer = GraphAnalyzer(
        top_n=settings.graph_top_n_concepts,
        k_samples=settings.graph_centrality_k_samples,
    )
    signals = (await analyzer.read_signals(db))[: settings.predict_top_signals]

    retrieved = await rag.get_context_for_text(
        text_query=body.topic_context,
        top_k=settings.rag_top_k,
        min_score=settings.rag_min_score,
        db=db,
    )
    log.info(
        "prediction_rag_sources",
        count=len(retrieved),
        signals_count=len(signals),
        topic_context=body.topic_context,
    )

    synthesizer = PredictionSynthesizer(
        model=settings.ollama_predict_model,
        timeout=settings.ollama_predict_timeout_seconds,
    )
    report = await synthesizer.synthesize(
        signals, topic_context=body.topic_context, sources=retrieved
    )

    archive = ReportArchive()
    report_id = await archive.save(
        session=db,
        topic_context=body.topic_context,
        signals=signals,
        report=report,
        model_name=settings.ollama_predict_model,
    )

    return GenerateResponse(id=str(report_id), report=report, sources=retrieved)


# ---------------------------------------------------------------------------
# Simulation endpoints (ARIS v3.0.0)
# ---------------------------------------------------------------------------

class SimulationJobResponse(BaseModel):
    job_id: str
    status: str = "queued"


class SimulationResultResponse(BaseModel):
    id: str
    topic_context: str
    simulation_config: dict
    results: dict
    model_name: str
    generated_at: str
    duration_seconds: float


@router.post("/simulation/run", response_model=SimulationJobResponse)
async def run_simulation(
    body: SimulationRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> SimulationJobResponse:
    """Dispatch an ARIS multi-agent simulation as a Celery task.

    If prediction_report_id is supplied the named report is used; otherwise
    the most recent report for the given topic_context is used.
    Returns a job_id for result polling via GET /simulation/results.
    """
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    if body.prediction_report_id:
        row = await db.scalar(
            select(PredictionReportRow).where(
                PredictionReportRow.id == body.prediction_report_id
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Prediction report not found")
    else:
        row = await db.scalar(
            select(PredictionReportRow)
            .where(PredictionReportRow.topic_context == body.topic_context)
            .order_by(PredictionReportRow.generated_at.desc())
            .limit(1)
        )
        if row is None:
            raise HTTPException(
                status_code=404,
                detail=f"No prediction report found for topic: {body.topic_context!r}",
            )

    # Lazy import avoids a potential circular-import chain at module load time
    from app.tasks.run_simulation import run_simulation_task  # noqa: PLC0415

    task = run_simulation_task.delay(
        prediction_report_dict=row.report,
        topic_context=body.topic_context,
        prediction_report_id=str(row.id),
        max_rounds=body.max_rounds,
    )
    log.info(
        "simulation_task_dispatched",
        job_id=task.id,
        topic_context=body.topic_context,
        max_rounds=body.max_rounds,
    )
    return SimulationJobResponse(job_id=task.id)


@router.get("/simulation/results", response_model=list[SimulationResultResponse])
async def get_simulation_results(
    topic_context: str = "AI/ML research",
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
    db: AsyncSession = Depends(get_db),
    _user: dict[str, Any] = Depends(get_current_user),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> list[SimulationResultResponse]:
    """Return recent ARIS simulation results for a topic context."""
    if not await rate_limiter.is_allowed(_user.get("sub", "anonymous")):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )

    rows = (
        await db.execute(
            select(SimulationResultRow)
            .where(SimulationResultRow.topic_context == topic_context)
            .order_by(SimulationResultRow.generated_at.desc())
            .limit(limit)
        )
    ).scalars().all()

    return [
        SimulationResultResponse(
            id=str(r.id),
            topic_context=r.topic_context,
            simulation_config=r.simulation_config,
            results=r.results,
            model_name=r.model_name,
            generated_at=r.generated_at.isoformat(),
            duration_seconds=r.duration_seconds,
        )
        for r in rows
    ]
