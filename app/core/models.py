from __future__ import annotations

from datetime import datetime
from typing import Literal

import uuid

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Paper(Base):
    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    arxiv_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    semantic_scholar_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    abstract: Mapped[str] = mapped_column(Text, nullable=False)
    authors: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    categories: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    graph_processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    cooccurrence_processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    __table_args__ = (Index("ix_papers_categories", "categories", postgresql_using="gin"),)


class KeywordCount(Base):
    """Time-series table — partition as a TimescaleDB hypertable on window_date."""

    __tablename__ = "keyword_counts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    keyword: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("keyword", "category", "window_date", name="uq_keyword_counts_kw_cat_date"),
        Index("ix_keyword_counts_keyword_category", "keyword", "category"),
        Index("ix_keyword_counts_window_date", "window_date"),
    )


TrendDirection = Literal["rising", "falling", "stable"]


class TrendScore(Base):
    """Time-series table — partition as a TimescaleDB hypertable on window_start."""

    __tablename__ = "trend_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    keyword: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    trend_direction: Mapped[TrendDirection] = mapped_column(String(16), nullable=False)
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("keyword", "category", "window_start", name="uq_trend_scores_kw_cat_start"),
        Index("ix_trend_scores_keyword_category", "keyword", "category"),
        Index("ix_trend_scores_window_start", "window_start"),
    )


CitationType = Literal["citation", "reference"]


class PaperCitation(Base):
    """Citation / reference edges fetched from Semantic Scholar."""

    __tablename__ = "paper_citations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_arxiv_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("papers.arxiv_id", ondelete="CASCADE"), nullable=False
    )
    cited_paper_id: Mapped[str] = mapped_column(String(64), nullable=False)
    citation_type: Mapped[CitationType] = mapped_column(
        Enum("citation", "reference", name="citation_type_enum"), nullable=False
    )
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "source_arxiv_id", "cited_paper_id", "citation_type",
            name="uq_paper_citations_src_cited_type",
        ),
        Index("ix_paper_citations_source_arxiv_id", "source_arxiv_id"),
        Index("ix_paper_citations_cited_paper_id", "cited_paper_id"),
    )


VelocityTrend = Literal["accelerating", "decelerating", "stable"]


class BridgeNodeScore(Base):
    """Betweenness-centrality scores for Concept nodes in the AGE graph."""

    __tablename__ = "bridge_node_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    concept_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    centrality_score: Mapped[float] = mapped_column(Float, nullable=False)
    graph_node_count: Mapped[int] = mapped_column(Integer, nullable=False)
    graph_edge_count: Mapped[int] = mapped_column(Integer, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_bridge_node_scores_concept_name", "concept_name"),)


class VelocityScore(Base):
    """Citation-rate acceleration for concepts, derived from keyword_counts time series."""

    __tablename__ = "velocity_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    concept_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    velocity: Mapped[float] = mapped_column(Float, nullable=False)
    acceleration: Mapped[float] = mapped_column(Float, nullable=False)
    trend: Mapped[VelocityTrend] = mapped_column(
        Enum("accelerating", "decelerating", "stable", name="velocity_trend_enum"),
        nullable=False,
    )
    weeks_of_data: Mapped[int] = mapped_column(Integer, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_velocity_scores_concept_name", "concept_name"),)


class PaperAuthor(Base):
    """Author records fetched from Semantic Scholar, linked by arXiv ID."""

    __tablename__ = "paper_authors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    paper_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("papers.arxiv_id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[str] = mapped_column(String(64), nullable=False)
    author_name: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("paper_id", "author_id", name="uq_paper_authors_paper_author"),
        Index("ix_paper_authors_paper_id", "paper_id"),
        Index("ix_paper_authors_author_id", "author_id"),
    )


class PaperExtraction(Base):
    """Raw LLM extraction output, archived verbatim, one row per paper.

    Re-extracting the corpus costs 222.6 hours on local Ollama, and `relation_builder`
    models only `concepts` and `methods` — `datasets` is parsed and then dropped, so the
    +144% dataset recovery Track 6 measured currently goes nowhere.

    This table decouples *capture* from *modelling*. The payload is stored exactly as the
    extractor produced it, so adding dataset edges, a mention-type discriminator, or any
    field nobody has thought of yet becomes a migration over existing rows instead of
    another nine-day run. `model` is recorded because payloads from different models are
    not comparable, which the historical `method one` contamination demonstrated.
    """

    __tablename__ = "paper_extractions"

    arxiv_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict[str, list[str]]] = mapped_column(JSONB, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    __table_args__ = (Index("ix_paper_extractions_extracted_at", "extracted_at"),)


class ConceptMention(Base):
    """Materialised (paper, concept) pairs lifted out of the AGE MENTIONS edges.

    Track 0. Replaces `keyword_counts` as the concept time-series source. Carrying
    `published_at` denormalised lets a concept series be bucketed at any resolution
    with no join, which removes both the 55-monthly-bucket ceiling and the TF-IDF
    token-matching hack (`keyword = ANY(tokens)`) that counted every paper using the
    word "models" as evidence for "Large Language Models".
    """

    __tablename__ = "concept_mentions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    arxiv_id: Mapped[str] = mapped_column(String(64), nullable=False)
    concept_raw: Mapped[str] = mapped_column(Text, nullable=False)
    concept_key: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "arxiv_id", "concept_key", name="uq_concept_mentions_paper_concept"
        ),
        Index("ix_concept_mentions_concept_key", "concept_key"),
        Index("ix_concept_mentions_published_at", "published_at"),
        Index("ix_concept_mentions_key_published", "concept_key", "published_at"),
    )


class ConceptCooccurrence(Base):
    """Weighted, deduplicated concept co-occurrence edges (Track 0).

    Replaces the AGE CO_OCCURS_WITH edges, which were unweighted, ~24% duplicated
    (multiplicity tracked how many times the build script had been re-run), and
    covered only papers published before 2025.

    Stored undirected with `concept_a < concept_b` enforced by the writer, so each
    pair appears exactly once instead of as two reciprocal rows.
    """

    __tablename__ = "concept_cooccurrence"

    concept_a: Mapped[str] = mapped_column(Text, primary_key=True)
    concept_b: Mapped[str] = mapped_column(Text, primary_key=True)
    weight: Mapped[int] = mapped_column(Integer, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    __table_args__ = (
        Index("ix_concept_cooccurrence_concept_a", "concept_a"),
        Index("ix_concept_cooccurrence_weight", "weight"),
    )


class User(Base):
    """Registered user for email/password authentication."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    lifetime_uploads: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (Index("ix_users_email", "email"),)


UserPaperStatus = Literal["pending", "processing", "processed", "failed"]


class UserPaper(Base):
    """Raw PDF uploaded by a user — deleted from volume after successful processing."""

    __tablename__ = "user_papers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    upload_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[UserPaperStatus] = mapped_column(String(16), nullable=False, default="pending")
    concept_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    __table_args__ = (
        Index("ix_user_papers_user_id", "user_id"),
        Index("ix_user_papers_status", "status"),
    )


class UserConcept(Base):
    """Concept extracted from a user's uploaded paper — scoped to user_id."""

    __tablename__ = "user_concepts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    concept: Mapped[str] = mapped_column(Text, nullable=False)
    paper_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_papers.id", ondelete="CASCADE"), nullable=False
    )
    weight: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    __table_args__ = (
        Index("ix_user_concepts_user_id", "user_id"),
        Index("ix_user_concepts_paper_id", "paper_id"),
    )


class UserGraphEdge(Base):
    """Co-occurrence edge between two concepts extracted from a user's papers."""

    __tablename__ = "user_graph_edges"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_concept: Mapped[str] = mapped_column(Text, nullable=False)
    target_concept: Mapped[str] = mapped_column(Text, nullable=False)
    edge_type: Mapped[str] = mapped_column(String(64), nullable=False, default="CO_OCCURS_WITH")
    weight: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (Index("ix_user_graph_edges_user_id", "user_id"),)


UserJobStatus = Literal["pending", "processing", "complete", "failed"]


class UserJob(Base):
    """Processing job for a user-uploaded paper — tracks Celery task lifecycle."""

    __tablename__ = "user_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_papers.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[UserJobStatus] = mapped_column(String(16), nullable=False, default="pending")
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_msg: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_user_jobs_user_id", "user_id"),
        Index("ix_user_jobs_paper_id", "paper_id"),
        Index("ix_user_jobs_status", "status"),
    )


class PredictionReportRow(Base):
    """Archived prediction reports generated by PredictionSynthesizer."""

    __tablename__ = "prediction_reports"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    topic_context: Mapped[str] = mapped_column(Text, nullable=False)
    signals_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    report: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_validated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_prediction_reports_topic_context", "topic_context"),
        Index("ix_prediction_reports_generated_at", "generated_at"),
    )


class SimulationResultRow(Base):
    """Persisted ARIS simulation results (v3.0.0)."""

    __tablename__ = "simulation_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    prediction_report_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("prediction_reports.id", ondelete="SET NULL"),
        nullable=True,
    )
    topic_context: Mapped[str] = mapped_column(Text, nullable=False)
    simulation_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    results: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index("ix_simulation_results_topic_context", "topic_context"),
        Index("ix_simulation_results_generated_at", "generated_at"),
        Index("ix_simulation_results_prediction_report_id", "prediction_report_id"),
    )
