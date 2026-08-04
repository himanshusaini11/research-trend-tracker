# Research Trend Tracker — Project Memory

## 1. Project Overview

A production-grade arXiv research trend tracker that ingests papers from the arXiv API, extracts
and time-series indexes keywords, computes trend scores, and exposes results via a FastAPI REST
API and a FastMCP server. LLM summarization of dominant research themes is provided via a local
Ollama model. Built as a modular monolith with a strict read/write split — Airflow owns all writes,
FastAPI and FastMCP own all reads.

v3.0.0 adds ARIS (Agentic Research Intelligence System) — a multi-agent debate simulation layer 
that stress-tests graph-grounded predictions through LangGraph-orchestrated expert persona agents 
(Researcher, VC, Policy Maker) and produces Probability of Adoption reports with Death Valley analysis.

## 2. Architecture

The system is a modular monolith where every module has a single responsibility and hard import
boundaries. The write path is entirely owned by Apache Airflow: a DAG calls `ArxivClient` to
fetch papers, `KeywordIndexer` to extract keywords, and `TrendWriter` to bulk-upsert into
`keyword_counts`; a second Airflow task calls `TrendScorer` to compute scores into `trend_scores`.
The read path is served by two interfaces — a FastAPI REST API (request-scoped AsyncSessions via
dependency injection) and a FastMCP server (session-scoped `AsyncSessionLocal` calls) — both of
which delegate all business logic to the `analytics` and `summarizer` modules. Redis is used for
Token Bucket rate limiting; PostgreSQL (TimescaleDB) stores all data.

```
research-trend-tracker/
├── app/
│   ├── core/           # Config, DB engines, models, Redis, auth, rate limiter, logger, metrics
│   ├── api/            # FastAPI routers (papers, trends, summarize, health, graph, search) + deps
│   ├── ingestion/      # ArxivClient, KeywordIndexer, TrendWriter, SemanticScholarClient
│   ├── analytics/      # TrendAggregator, TrendScorer, TopicClusterer, VelocityTracker
│   ├── summarizer/     # TrendSummarizerChain (Ollama via LangChain)
│   ├── services/       # embedding.py, rag.py, rag_prompt.py (v2.4.0 RAG pipeline)
│   ├── tasks/          # embed_papers.py (Celery batch embedding task)
│   ├── mcp_server/     # FastMCP server + 5 tools
│   └── graph/          # Apache AGE graph: EntityExtractor, RelationBuilder,
│       ├── extractors/ #   pluggable LLM backends (Ollama, AnthropicHaiku, AnthropicSonnet)
│       │               # BridgeNodeDetector, GraphAnalyzer, PredictionSynthesizer, ReportArchive
├── airflow/dags/       # arxiv_ingestion_dag.py — orchestrates write path end-to-end
├── alembic/            # DB migrations (8 total, incl. AGE extension + v2 tables + pgvector)
├── frontend/           # Vue 3 + Vite + TailwindCSS + D3.js
│   └── src/
│       ├── views/      # Login, Dashboard, KnowledgeGraph, PredictionReport, VelocityChart
│       ├── components/ # GraphPanel (D3 Canvas), ConceptChat (Ollama), NavBar, TrendBar…
│       ├── stores/     # auth.js, graph.js (Pinia)
│       └── services/   # api.js (Axios + JWT interceptor)
├── infra/
│   ├── docker/         # Multi-stage Dockerfile + Dockerfile.postgres (AGE + pgvector)
│   └── aws/            # ECS Fargate scaffolding (not yet deployed)
├── scripts/
│   ├── dashboard.py           # Streamlit live dashboard
│   ├── run_graph_pipeline.py  # Full pipeline: extract → graph → analyze → predict
│   ├── backfill_historical.py # Bulk arXiv + Semantic Scholar ingestion
│   ├── build_cooccurrence.py  # Standalone CO_OCCURS_WITH edge builder (one-off, ~28h)
│   ├── snapshot_db.py         # pg_dump backup to /Volumes/MyProjects/Backup/
│   └── validate_prediction.py # Record prediction accuracy after the fact
└── tests/
    ├── unit/           # No DB/Redis — mock all I/O
    └── integration/    # testcontainers Postgres + Redis
```

## 3. Tech Stack

| Layer          | Technology                        | Version       | Notes                                                        |
|----------------|-----------------------------------|---------------|--------------------------------------------------------------|
| API            | FastAPI + Uvicorn                 | ≥0.135 / 0.41 | Async, CORS middleware, Prometheus                           |
| Language       | Python                            | 3.12          | Strict type hints, Pydantic v2                               |
| ORM            | SQLAlchemy                        | ≥2.0.48       | mapped_column style, async engine                            |
| Driver         | asyncpg / psycopg2-binary         | ≥0.31 / 2.9   | asyncpg for app, psycopg2 for Alembic                        |
| Migrations     | Alembic                           | ≥1.18.4       | autogenerate from models                                     |
| DB             | PostgreSQL 16 + TimescaleDB       | latest-pg16   | hypertables for keyword_counts/scores                        |
| Vector store   | pgvector                          | ≥0.8.x        | ANN search on paper_embeddings, ivfflat index, cosine metric |
| Embedding      | mxbai-embed-large via Ollama      | —             | 1024-dim abstract embeddings, batch size 32                  |
| Cache          | Redis                             | 7-alpine      | Token Bucket rate limiting + Celery broker                   |
| Redis client   | redis-py                          | ≥7.3.0        | Async client via `redis.asyncio`                             |
| LLM            | Ollama (host machine only)        | —             | Runs on Mac Studio host, NOT in Docker. All containers reach it via host.docker.internal:11434 |
| LLM client     | LangChain + langchain-ollama      | ≥1.2 / 1.0    | Stateless chain, per-request instance                        |
| Agent Orchestration | LangGraph                    | >=1.1.5,<1.2.0| StateGraph for ARIS simulation engine                        |
| Graph DB       | Apache AGE                        | 1.6.0-rc0     | openCypher on Postgres, zero new containers                  |
| Graph lib      | networkx                          | ≥3.0          | Approximate betweenness centrality k=100                     |
| Graph viz      | pyvis                             | ≥0.3.2        | Interactive HTML graph in Streamlit                          |
| Frontend       | Vue 3 + Vite                      | 3.x / 5.x     | D3.js Canvas force graph, TailwindCSS                        |
| Visualization  | D3.js                             | 7.x           | Canvas force graph, bar charts                               |
| LLM API        | Anthropic SDK                     | latest        | Batch API for large-scale entity extract                     |
| Citations      | Semantic Scholar API              | —             | 100 req/5 min free tier                                      |
| MCP            | FastMCP                           | ≥3.1.0        | 5 tools: trends, papers, summarize, graph, predictions       |
| Scheduler      | Apache Airflow                    | 3.1.8 (docker)| docker-compose.airflow.yml; 3.0.x ships SA 1.4 — use 3.1.x+ |
| Observability  | Prometheus + Grafana              | —             | prometheus-fastapi-instrumentator                            |
| Logging        | structlog                         | ≥25.5.0       | JSON, includes request_id/module/duration                    |
| Auth           | python-jose + passlib             | ≥3.5 / 1.7   | JWT HS256 + API key dual auth                                |
| Testing        | pytest + pytest-asyncio           | ≥9.0 / 1.3   | asyncio_mode=auto, session event loop                        |
| Containers     | testcontainers                    | ≥4.14.1       | postgres:16, redis:7-alpine                                  |
| HTTP client    | httpx                             | ≥0.28.1       | Used in tests (ASGITransport)                                |
| Package mgmt   | uv                                | —             | ALWAYS use uv, never pip                                     |
| Dashboard      | Streamlit + Plotly                | ≥1.55 / 6.6  | scripts/dashboard.py, dark IBM Plex theme                    |

## 4. Key Design Decisions

- **uv over pip/poetry**: uv provides fast, reproducible installs with lockfile support and
  first-class pyproject.toml integration. Faster than pip, simpler than poetry, consistent
  across dev/CI/Docker.

- **Modular monolith over microservices**: Module boundaries are enforced by import rules (see
  Module Responsibilities table below). Single deployment avoids distributed systems complexity
  while preserving clean architecture — modules can be extracted to services in v2 if needed.

- **Airflow over APScheduler**: Airflow provides a UI, task retries with backoff, failure callbacks,
  and DAG lineage. APScheduler runs in-process and lacks observability; at production scale a
  dedicated scheduler is essential. All Airflow tasks require `retries=3`, `retry_delay=5min`.

- **TimescaleDB for keyword_counts and trend_scores**: These are append-heavy time-series tables.
  TimescaleDB hypertable partitioning enables fast time-range queries and automatic chunk management
  without application-level sharding. Standard Postgres for the `papers` table.

- **Async engine at module level but sync engine lazy**: The async engine (`create_async_engine`)
  is created once at `database.py` import time — shared across all request lifetimes. The sync
  engine for Alembic is created lazily via `get_sync_engine()` so psycopg2 connections are never
  held open by the async app process.

- **ANY() instead of contains() for array membership**: `category == any_(Paper.categories)`
  generates `'cs.AI' = ANY(categories)`, which PostgreSQL evaluates correctly. The alternative
  `Paper.categories.contains(pg_array([category]))` generates `categories @> ARRAY[...]` which
  had matching failures in practice despite data being present.

- **JWT + API key dual auth with any-of pattern**: `get_current_user` tries JWT bearer token
  first, then falls back to `X-API-Key` header. Both paths return the same `{"sub": identity}`
  dict so all downstream router code is auth-method-agnostic.

- **Token Bucket rate limiting per identity not per IP**: IP-based limiting is trivially bypassed
  via proxies. Token Bucket keyed on the `sub` claim (or API key) ties limits to authenticated
  identities and supports burst traffic (`RATE_LIMIT_BURST`) while protecting against abuse.

- **No OpenSearch (SQL aggregations are sufficient)**: Trend analytics are `GROUP BY keyword,
  category` with time-window filtering — standard SQL on indexed columns. OpenSearch would add
  index management and operational complexity for no benefit at current data volume.

- **Mock TrendSummarizerChain in integration tests**: LLM calls are non-deterministic, slow (up
  to 120s), and require Ollama running. `unittest.mock.patch + AsyncMock` lets integration tests
  cover the full HTTP layer and auth path without flakiness or external dependencies.

- **pgvector over dedicated vector store (Qdrant, Milvus, Weaviate)**: At 145K papers × 1024
  dims, pgvector on the existing Postgres instance handles ANN search without a new container.
  Dedicated vector DBs add operational complexity with no recall or latency benefit at this scale.
  Revisit at 10M+ papers if p99 latency becomes a constraint.

- **Separate paper_embeddings table (not inline column)**: Keeps `papers` table unmodified on a
  live 145K-row dataset. Idempotency check is trivially `WHERE paper_id NOT IN (SELECT paper_id
  FROM paper_embeddings)`. `embedded_at` timestamp enables incremental re-embedding runs.

- **ivfflat over hnsw for pgvector index**: Faster build time, lower memory footprint, sufficient
  recall at 145K rows. `lists=100` for dev slice; scale to `lists=1000` at full 145K corpus.
  Switch to hnsw only if recall is measured to be insufficient.

## 5. Module Responsibilities

**core/**: Houses all infrastructure concerns. `config.py` exposes a `Settings` singleton via
pydantic-settings (env vars, `.env` file). `models.py` defines SQLAlchemy 2.0 ORM models:
`Paper`, `KeywordCount`, `TrendScore`. `database.py` creates the async engine at import time,
exposes `AsyncSessionLocal`, and provides a lazy `get_sync_engine()` for Alembic. `security.py`
provides `create_access_token` / `decode_access_token`. `rate_limiter.py` implements Redis Token
Bucket. `cache.py` manages the Redis async client lifecycle. `logger.py` configures structlog JSON
output. `metrics.py` instruments FastAPI with Prometheus. `exceptions.py` defines `NotFoundError`,
`LLMError`, etc. Must NOT contain business logic.

**ingestion/**: Owns the arXiv write path. `ArxivClient` fetches papers via the arXiv Atom API
(`https://export.arxiv.org/api/query`), parses XML with feedparser, returns `ArxivPaper` Pydantic
models. `KeywordIndexer` extracts top-N keywords per paper using TF-IDF with stopword filtering
(`extraction_method="tfidf_counter"`). `TrendWriter.write_keywords()` accepts a `papers` list,
builds an `arxiv_id→categories` map, aggregates `(keyword, category)` pairs via `Counter` to avoid
`CardinalityViolationError`, then bulk-upserts into `keyword_counts` with
`ON CONFLICT DO UPDATE SET count += excluded.count`. Must NOT expose HTTP endpoints.

**analytics/**: Owns all read-side analytics. `TrendAggregator.get_trending_keywords()` queries
`keyword_counts` for a category + time window, returns `TrendWindow` objects sorted by count.
`TrendScorer.score_and_persist()` computes `trend_scores` by comparing current-window frequencies
against a rolling baseline, upserts results. `TrendScorer.get_top_trends()` returns pre-scored
trends for quick reads. `TopicClusterer` groups keywords by common prefix heuristic into topic
clusters (upgrade to BERTopic in v2). Must NOT touch API request/response objects.

**summarizer/**: Owns LLM interaction. `TrendSummarizerChain` takes a list of keywords and calls
Ollama via `langchain-ollama`, returning a `TrendSummaryOutput` Pydantic model with `summary`,
`keywords_covered`, `model_used`, and `generated_at`. The chain is stateless — a new instance is
created per call with injected `ollama_url`, `model`, and `timeout`. Must NOT know about DB schema.

**services/**: Owns RAG pipeline concerns (v2.4.0). `embedding.py` calls Ollama
`/api/embeddings` for mxbai-embed-large vectors. `rag.py` executes pgvector cosine similarity
queries against `paper_embeddings`. `rag_prompt.py` builds LLM prompts injecting retrieved paper
context with numbered citations. May import from `core/` only. Must NOT import from `api/`,
`analytics/`, or `summarizer/`.

**tasks/**: Celery task definitions. `embed_papers.py` batches unembedded papers, calls
`services/embedding.py`, writes to `paper_embeddings`. Idempotent — safe to re-run. Must NOT
import from `api/`. Follows the same pattern as `user_papers` tasks from v2.3.0.

**mcp_server/**: Wraps analytics and summarizer as FastMCP tools. `server.py` creates
`mcp = FastMCP("research-trend-tracker")` and imports `tools` after (avoids circular imports).
`tools.py` registers three async tools: `get_trends` (trending keywords for a category window),
`get_top_papers` (recent papers filtered by category using `ANY()`), and `summarize_week` (calls
TrendAggregator then TrendSummarizerChain). Each tool opens its own `AsyncSessionLocal` context.
Must NOT duplicate logic from analytics or summarizer modules.

**api/**: FastAPI routers registered in `main.py`. `deps.py` provides: `get_db` (yields
`AsyncSession`), `get_current_user` (any-of JWT bearer or `X-API-Key`), `get_rate_limiter`
(returns `RateLimiter` instance). Rate limit check is performed in each router handler, keyed on
`_user["sub"]`. `main.py` registers CORS middleware, Prometheus metrics via `setup_metrics(app)`,
and all four routers. Must NOT contain business logic.

## 6. Database Schema

```sql
-- papers: one row per arXiv paper
CREATE TABLE papers (
    arxiv_id    TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    abstract    TEXT NOT NULL,
    authors     TEXT[] NOT NULL,
    categories  TEXT[] NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_papers_published_at ON papers (published_at DESC);
CREATE INDEX ix_papers_categories   ON papers USING GIN (categories);

-- keyword_counts: append-heavy time-series (TimescaleDB hypertable on window_date)
CREATE TABLE keyword_counts (
    id          BIGSERIAL PRIMARY KEY,
    keyword     TEXT NOT NULL,
    category    TEXT NOT NULL,
    window_date TIMESTAMPTZ NOT NULL,
    count       INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT uq_keyword_counts UNIQUE (keyword, category, window_date)
);
CREATE INDEX ix_keyword_counts_window_date ON keyword_counts (window_date DESC);
-- UNIQUE (keyword, category, window_date) is the upsert target:
--   ON CONFLICT DO UPDATE SET count = count + excluded.count

-- trend_scores: computed trend signal (TimescaleDB hypertable on window_start)
CREATE TABLE trend_scores (
    id           BIGSERIAL PRIMARY KEY,
    category     TEXT NOT NULL,
    keyword      TEXT NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    window_end   TIMESTAMPTZ NOT NULL,
    score        FLOAT NOT NULL,
    CONSTRAINT uq_trend_scores UNIQUE (category, keyword, window_start)
);
CREATE INDEX ix_trend_scores_window_start ON trend_scores (window_start DESC);
-- UNIQUE (category, keyword, window_start) is the upsert target for idempotent scoring runs

-- paper_embeddings: abstract embeddings for semantic search (pgvector, v2.4.0)
-- Separate table intentionally — keeps papers table unmodified, enables idempotency tracking
CREATE TABLE paper_embeddings (
    paper_id    BIGINT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    embedding   vector(1024) NOT NULL,
    embedded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ON paper_embeddings USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);
-- ivfflat lists=100 for dev/small slice; bump to lists=1000 when all 145K papers are embedded
-- Cosine distance operator: <=> (mxbai-embed-large is trained for cosine similarity)
```

## 7. API Endpoints

| Method | Path                              | Auth          | Rate Limited | Returns                                                                     |
|--------|-----------------------------------|---------------|--------------|-----------------------------------------------------------------------------|
| GET    | /health                           | None          | No           | `{"status": "ok"}`                                                          |
| GET    | /api/v1/papers                    | JWT / API key | Yes          | List of paper objects (≤50, ≤90d)                                           |
| GET    | /api/v1/papers/{arxiv_id}         | JWT / API key | No           | Single paper object or 404                                                  |
| GET    | /api/v1/trends                    | JWT / API key | Yes          | List of `{keyword, count}` objects                                          |
| GET    | /api/v1/trends/summary            | JWT / API key | Yes          | `AnalyticsResult` (scored trends)                                           |
| POST   | /api/v1/summarize                 | JWT / API key | Yes          | `TrendSummaryOutput` (LLM response)                                         |
| GET    | /api/v1/search                    | JWT / API key | Yes          | `{results: [{paper_id, title, score, abstract_snippet, published_at}]}`     |
| GET    | /graph/top-concepts               | JWT / API key | Yes          | List of `ConceptSignal` (ranked by composite score)                         |
| GET    | /graph/concepts                   | JWT / API key | Yes          | Paginated `ConceptSignal` list (limit/offset)                               |
| GET    | /graph/stats                      | JWT / API key | Yes          | `{papers_processed, last_run}`                                              |
| GET    | /graph/predictions/latest         | JWT / API key | Yes          | List of `ArchivedReport`                                                    |
| POST   | /graph/predictions/generate       | JWT / API key | Yes          | `GenerateResponse` (report + sources)                                       |
| POST   | /graph/simulation/run             | JWT / API key | Yes          | `{"job_id": str}` — dispatches Celery task (v3.0.0)                        |
| GET    | /graph/simulation/results         | JWT / API key | Yes          | List of recent `SimulationResultRow` (v3.0.0)                               |

Query params: `/api/v1/papers` accepts `category` (required), `days_back` (1–90, default 7),
`limit` (1–50, default 10). `/api/v1/trends` accepts `category`, `window_days` (1–90), `top_n` (1–100).
`/api/v1/summarize` body: `SummarizeRequest` with `category`, `window_days`, `top_n`.
`/api/v1/search` accepts `q` (required), `top_k` (1–20, default 10), `min_score` (0.0–1.0, default 0.7).
`/graph/top-concepts` accepts `paper_from` / `paper_to` (ISO dates, optional).
`/graph/concepts` accepts `limit` (1–1000, default 200), `offset` (default 0).
`/graph/predictions/latest` accepts `topic_context` (default `"AI/ML research"`), `limit` (1–20, default 5).
`/graph/simulation/run` body: `SimulationRequest` with `topic_context`, `prediction_report_id` (optional), `max_rounds` (default 3).
`/graph/simulation/results` accepts `topic_context`, `limit` (1–20, default 5).

## 8. Environment Variables

| Variable                          | Required | Default                  | Description                             |
|-----------------------------------|----------|--------------------------|-----------------------------------------|
| `APP_ENV`                         | No       | `development`            | App environment (development/production)|
| `DEBUG`                           | No       | `false`                  | FastAPI debug mode                      |
| `POSTGRES_HOST`                   | No       | `localhost`              | PostgreSQL host                         |
| `POSTGRES_PORT`                   | No       | `5432`                   | PostgreSQL port                         |
| `POSTGRES_USER`                   | No       | `rtt`                    | PostgreSQL user                         |
| `POSTGRES_PASSWORD`               | **Yes**  | —                        | PostgreSQL password (no default)        |
| `POSTGRES_DB`                     | No       | `rtt`                    | PostgreSQL database name                |
| `REDIS_HOST`                      | No       | `localhost`              | Redis host                              |
| `REDIS_PORT`                      | No       | `6379`                   | Redis port                              |
| `REDIS_PASSWORD`                  | No       | `""`                     | Redis password (empty = no auth)        |
| `REDIS_DB`                        | No       | `0`                      | Redis database index                    |
| `JWT_SECRET`                      | **Yes**  | —                        | Secret key for JWT signing (no default) |
| `JWT_ALGORITHM`                   | No       | `HS256`                  | JWT signing algorithm                   |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | No       | `60`                     | Token lifetime in minutes               |
| `OLLAMA_URL`                      | No       | `http://localhost:11434` | Ollama API base URL. Use `http://host.docker.internal:11434` inside Docker containers. |
| `OLLAMA_MODEL`                    | No       | `llama3.2`               | Ollama model name                       |
| `OLLAMA_SIMULATION_MODEL`         | **Yes**  | —                        | Ollama model for ARIS simulation agents — set in `.env.params` |
| `OLLAMA_REQUEST_TIMEOUT_SECONDS`  | No       | `120`                    | LLM request timeout                     |
| `ARXIV_CATEGORIES`                | No       | `["cs.AI","cs.LG","cs.CL","stat.ML"]` | JSON array or comma-sep    |
| `ARXIV_MAX_RESULTS_PER_FETCH`     | No       | `500`                    | Max papers per category per fetch       |
| `ARXIV_FETCH_DELAY_SECONDS`       | No       | `3.0`                    | Politeness delay between API calls      |
| `RATE_LIMIT_REQUESTS`             | No       | `60`                     | Token Bucket refill rate (per window)   |
| `RATE_LIMIT_WINDOW_SECONDS`       | No       | `60`                     | Token Bucket window duration            |
| `RATE_LIMIT_BURST`                | No       | `10`                     | Token Bucket max burst tokens           |
| `EMBED_MODEL`                     | No       | `mxbai-embed-large`      | Ollama embedding model name             |
| `EMBED_BATCH_SIZE`                | No       | `32`                     | Papers per embedding batch (Celery task)|
| `RAG_TOP_K`                       | No       | `5`                      | Default number of retrieved RAG sources |
| `RAG_MIN_SCORE`                   | No       | `0.7`                    | Minimum cosine similarity score (0–1)   |

## 9. Running the Project

```bash
# 1. Start backing services (postgres/timescaledb, redis, prometheus, grafana)
# NOTE: Ollama runs on the Mac Studio host machine only — do NOT start an Ollama Docker container.
# docker-compose.yml has no ollama service. Ensure Ollama is running locally before starting the stack.
docker compose up -d

# 2. Run DB migrations
uv run alembic upgrade head

# 3. Start the API server
uv run uvicorn app.main:app --reload

# 4. Run ingestion manually (fetches arXiv, indexes keywords, computes trend scores)
uv run python -c "
import asyncio
from app.ingestion.arxiv_client import ArxivClient
from app.ingestion.keyword_indexer import KeywordIndexer
from app.ingestion.trend_writer import TrendWriter
from app.analytics.trend_scorer import TrendScorer
from app.core.database import AsyncSessionLocal
asyncio.run(main())  # see airflow/dags/arxiv_ingestion_dag.py for full pattern
"

# 5. Start Airflow (scheduled ingestion)
docker compose -f docker-compose.airflow.yml up -d

# 6. Start the Streamlit dashboard
uv run streamlit run scripts/dashboard.py

# 7. Run tests with coverage
uv run pytest tests/ -v --cov=app

# 8. Generate a JWT token for dashboard / curl testing
uv run python -c "from app.core.security import create_access_token; print(create_access_token({'sub':'demo'}))"

# 9. Trigger embedding batch manually (v2.4.0)
uv run celery -A app.tasks call app.tasks.embed_papers.embed_unprocessed_papers

# 10. Test semantic search endpoint
curl -H "Authorization: Bearer <token>" \
  "http://localhost:8000/api/v1/search?q=diffusion+models+image+generation&top_k=5"
```

## 10. Known Issues & Future Work

- `trend_writer.py` coverage fixed (now ≥98%) — Counter aggregation + per-category upsert path
  fully covered by dedicated integration test
- `mcp_server/` coverage fixed — unit tests added with mocked AsyncSessionLocal
- `TopicClusterer` still uses a simple prefix heuristic — BERTopic planned for v3
- **Velocity signal mismatch** — LLM extracts multi-word Title Case concepts ("Large Language
  Models") while `keyword_counts` stores lowercase TF-IDF unigrams ("learning", "models"). Token-
  based matching (`WHERE keyword = ANY(:tokens)`) is a workaround; phrase-level storage planned v3
- **Concept deduplication gap** — "Large Language Models" and "large language models" are separate
  graph nodes. pgvector nearest-neighbour deduplication now feasible via v2.4.0 `paper_embeddings`
  table — planned for v3
- `ArxivClient` fetches one category at a time sequentially — could parallelize with
  `asyncio.gather` for faster ingestion runs
- Frontend Predictions view: fixed (was `confidenceClass` renamed to `confidenceBadgeStyle` but
  one `PredictionCard` prop call was missed; resolved in v2.2.0)
- `paper_embeddings` table currently has ~2,100 rows — full 145K embed deferred indefinitely 
  (compute cost prohibitive on local hardware). ivfflat `lists=1000` migration (`7cce8d1f124a`) 
  will NOT be applied — current `lists=100` index is sufficient for 2,100 rows. RAG pipeline functional at current scale.


## 11. Development Rules

### Package Management — ALWAYS use uv
```bash
uv run pytest                  # run tests
uv run uvicorn app.main:app    # run server
uv add <package>               # add dependency
uv sync                        # install from lockfile
```
NEVER use `pip install` directly. NEVER use `python` directly — always `uv run python`.

### Python Standards
- Python 3.12, strict type hints on all functions and return values
- Pydantic v2 for all request/response schemas and settings
- `async`/`await` for all database and HTTP operations
- Max line length: 100 characters
- All config via `app/core/config.py` using `pydantic-settings` — NEVER hardcode secrets

### Error Handling
- Raise typed exceptions from `app/core/exceptions.py`
- Never return bare 500s — all errors must be caught and returned as structured JSON
- Log all exceptions with `structlog` context

### Security — non-negotiable
- All endpoints (except `/health`) require JWT or API key auth via `app/api/deps.py`
- Rate limiting applied at the router level using `app/core/rate_limiter.py` (Token Bucket / Redis)
- No secrets in code, compose files, or logs — use `.env` loaded via `pydantic-settings`
- `mypy`: strict = true, ignore_errors = false — no exceptions

### Database
- All models in `app/core/models.py` — SQLAlchemy 2.0 style (`mapped_column`, not `Column`)
- All migrations via Alembic: `uv run alembic revision --autogenerate -m "description"`
- Never modify DB schema directly — always through migrations
- TimescaleDB hypertables for `keyword_counts` and `trend_scores`
- Do NOT add `index=True` to a column that already has an explicit `Index(...)` in `__table_args__`
  — this causes `DuplicateTableError` on `create_all`

### Testing — strict standards
- NEVER use `assert status_code in [200, 500]` — assert the exact expected status code
- Unit tests in `tests/unit/` — no DB or Redis, mock all I/O
- Integration tests in `tests/integration/` — use testcontainers for real Postgres + Redis
- Minimum 80% coverage enforced via pytest config (`--cov-fail-under=80`)
- Run tests before committing: `uv run pytest`

### Observability
- All request metrics via Prometheus (`app/core/metrics.py`)
- Structured JSON logging via `structlog` — include `request_id`, `module`, `duration_ms`
- No `print()` statements — always use the logger

### Module Boundary Rules
| Module        | Owns                                                            | Must NOT                              |
|---------------|-----------------------------------------------------------------|---------------------------------------|
| `core/`       | Config, DB, Redis, auth, rate limiter, logger, metrics, models | Contain business logic                |
| `analytics/`  | Trend scoring, aggregation, topic clustering                    | Touch API request/response objects    |
| `ingestion/`  | arXiv fetching, keyword indexing, DB writes                     | Expose HTTP endpoints                 |
| `summarizer/` | LLM chain, prompts                                              | Know about DB schema                  |
| `services/`   | Embedding calls, pgvector retrieval, RAG prompt building        | Import from api/, analytics/, summarizer/ |
| `tasks/`      | Celery task definitions (embedding batch)                       | Import from api/                      |
| `api/`        | Routers, deps, auth middleware                                  | Contain business logic                |
| `mcp_server/` | FastMCP tools                                                   | Duplicate logic from analytics/summ.  |
| `airflow/`    | DAG orchestration only                                          | Contain indexing or scoring logic     |

### What NOT to Do
- Do not use `pg_array` / `contains()` for array membership — use `any_()` (see §4)
- Do not create a new `TrendSummarizerChain` instance per module import — create per call
- Do not add `index=True` to time-series columns that have explicit `Index(...)` in table args
- Do not store keywords under category `"all"` — always map to actual paper categories
- Middleware must be registered in `main.py` — defining it elsewhere has no effect
- Do not use `st.cache_data`-wrapped functions inside other `st.cache_data` functions with
  differing cache keys — call the underlying data source directly to avoid key collisions
- Do not call `embedding.py` from `summarizer/` or `analytics/` — route through `services/` only
- Do not use hnsw index for pgvector until ivfflat recall is measured and found insufficient
- Do not pass `"think": true` to Ollama for simulation agents — qwen3.5:27b chain-of-thought 
  breaks JSON-only output; always use `"think": false` in _call_persona payloads
- Do NOT add an ollama service to docker-compose.yml — Ollama runs on the Mac Studio host machine
  only (decision from v1.0.0). All Docker containers reach it via `http://host.docker.internal:11434`.
  Every app/worker/beat service must have `extra_hosts: ["host.docker.internal:host-gateway"]` and
  `OLLAMA_URL=http://host.docker.internal:11434` in their environment block.


## 12. v2.0 — Knowledge Graph + Prediction Engine

### Goal
Build a graph-grounded prediction system on top of the existing infrastructure.
LLM synthesizes structured reports from graph signals — it does NOT do analysis.

### New modules (follows existing module boundary rules)
- `app/graph/` — Apache AGE graph operations, entity extraction, relation builder
- `app/ingestion/semantic_scholar.py` — Semantic Scholar API client (citation edges)

### New infrastructure (zero new containers)
- Apache AGE as a Postgres extension — install into existing postgres container
- New tables: `paper_citations`, `paper_authors`, `prediction_reports`

### Graph storage decision
Apache AGE (openCypher on Postgres). NOT Neo4j — adds container overhead with no benefit at this scale.

### Build sequence
- Week 1: Semantic Scholar integration + entity extractor
- Week 2: AGE setup + relation builder  
- Week 3: Bridge node detector + velocity tracker
- Week 4: Prediction synthesizer + report archive
- Week 5: Streamlit graph viz + MCP tools

### New Airflow DAG conventions
- All new DAG tasks follow existing pattern in `airflow/dags/arxiv_ingestion_dag.py`
- `retries=3`, `retry_delay=5min` required on all tasks
- Semantic Scholar rate limit: 100 req/5 min — use exponential backoff

### New env vars (add to .env.example)
- `SEMANTIC_SCHOLAR_API_KEY` — optional, increases rate limit
- `SEMANTIC_SCHOLAR_BASE_URL` — default: `https://api.semanticscholar.org/graph/v1`

## 13. v2.1.0 — Vue 3 + D3.js Frontend

**Stack:** Vue 3 + Vite + TailwindCSS + D3.js (Canvas renderer)
**Port:** 3001 (Docker nginx), 5173/5174 (Vite dev server)

**Views:**
- **Knowledge Graph** — D3 Canvas force simulation, 200 concept nodes, split-view layout
  (70% graph / 30% detail panel), Ollama-powered concept chat (`ConceptChat.vue`)
- **Predictions** — structured report cards (`PredictionCard.vue`), confidence badges
  (high=green/medium=yellow/low=red), archive timeline
- **Velocity** — D3 SVG bar charts with hover tooltips, sortable concept signals table

**Key implementation details:**
- `GraphPanel.vue` uses Canvas renderer (not SVG) for 200-node performance: D3 force simulation
  drives physics, `requestAnimationFrame`-equivalent via simulation tick redraws canvas each step
- Node radius normalized by max composite score: `score / maxScore * 35 + 5` → 5–40px range
- Edges derived from shared concept tokens (length > 3), top 100 by weight
- Labels shown for top-30 nodes only; edges derived only among top-50 nodes
- Position clamping on each tick: `d.x = Math.max(r, Math.min(canvasW - r, d.x))`
- `ConceptChat.vue` calls Ollama `/api/chat` directly from browser (no backend proxy needed)
- Zoom/pan via `d3.zoom()` stored as `currentTransform`; double-click zooms to node

**Auth:** JWT token stored in Pinia auth store (`localStorage`), router guard on all
`/dashboard/*` routes, axios interceptor adds Bearer header.

**API:** Axios client (`services/api.js`) → FastAPI at `VITE_API_BASE_URL` (default `localhost:8000`)

**Docker:** `frontend/` service in `docker-compose.yml`, nginx reverse proxy serves built `/dist`

## 14. v2.2.0 — Data Pipeline Stabilization

**Status: Complete**

**Dataset:** 144,997 papers at the time of writing; **now 337,325 papers spanning
2022-01-01 → 2026-07-20** across 9 categories (measured 2026-07-31).
**Categories:** cs.AI, cs.LG, cs.CL, cs.CV, cs.NE, stat.ML, cs.IR, eess.SP, eess.IV

**Pipeline improvements shipped:**
- `graph_processed_at` timestamp on papers table — idempotent extraction (skip already-processed)
- Stage flags: `--skip-extraction`, `--skip-graph`, `--skip-analysis`, `--skip-prediction`
- `--monthly-batches` flag — uses paper `published_date` as keyword bucket timestamp (not ingest date)
- Pluggable LLM backends: `OllamaExtractor`, `AnthropicHaikuExtractor`, `AnthropicSonnetExtractor`
  all inherit from `BaseExtractor`; select via `--backend ollama|anthropic-haiku|anthropic-sonnet`
- Concurrent Ollama extraction: `--concurrency N` with `asyncio.Semaphore`
- Unicode surrogate strip: `str(v).encode("utf-8","ignore").decode("utf-8")` in `_coerce_list()`
  — prevents asyncpg `UnicodeEncodeError` from LLM-generated surrogates
- Token-based velocity matching: `_concept_to_tokens()` splits Title Case LLM phrases into
  lowercase tokens, queries `WHERE keyword = ANY(:tokens)` — bridges LLM ↔ TF-IDF gap
- Anthropic batch `custom_id` sanitization: arXiv IDs contain `.` which violates Anthropic's
  `^[a-zA-Z0-9_-]{1,64}$` pattern; fixed with `_sanitize_id()` + reverse `id_map` dict
- `build_cooccurrence.py`: **DEPRECATED — do not run.** Built CO_OCCURS_WITH per-paper via
  cypher MERGE (~28 h, stopped at 2024-12-31, unweighted, non-idempotent). Superseded by
  `scripts/rebuild_concept_graph.py`, which does the full corpus set-based in ~51 s.
- `snapshot_db.py`: `pg_dump` backup to `/Volumes/MyProjects/Backup/research-trend-tracker/`

**Graph state (measured 2026-07-31 — supersedes the March 2026 figures):**
- **337,325 papers**, published 2022-01-01 → 2026-07-20 (the "144,997 papers, 2022–2024"
  figure above is stale; it predates the backfill)
- 1,687,985 MENTIONS edges · 795,583 USES_METHOD edges · 1,206,519 `Concept` nodes
- **CO_OCCURS_WITH is deprecated.** It covered only papers up to 2024-12-31 (43% of the
  corpus), carried no weights, and multiplied on re-runs. Replaced by the relational
  `concept_mentions` / `concept_cooccurrence` tables — see §17.
- 4,900 of 337,325 papers embedded (1.5%) — full embed still deferred

**Knowledge graph analysis results — DO NOT TRUST THE MARCH 2026 FIGURES BELOW.**
They were produced by the pre-Track-0 pipeline and are artifacts:
- "Deep Reinforcement Learning, vel=+125/week" came from a velocity computed over
  `keyword_counts` TF-IDF **unigrams** matched with `ANY(:tokens)`, so it summed papers
  about unrelated concepts sharing a word.
- "17 accelerating · 106 stable · 77 decelerating" was computed over a graph missing
  19 months of papers, with an incomplete trailing bucket dragging every score negative.
- Prediction report `34131e7c-a9fd-4033-a841-f741175a755a` rests on those inputs.
- DB backup: `rtt_backup_with_graph_20260326.dump` (108 MB) — still valid as a snapshot.

See `docs/PREDICTION_ENGINE_PLAN.md` §2 for the full defect analysis and §7 for what
Track 0 replaced.

## 15. v2.4.0 — RAG Pipeline

**Status: Complete (v2.4.0 tagged, pushed to main)**

### Goal
Semantic search over 145K paper abstracts. RAG-grounded prediction reports with cited sources.
The LLM receives retrieved paper context and cites sources — it does NOT hallucinate references.

### New modules (follows existing module boundary rules)
- `app/services/embedding.py` — Ollama embedding calls (mxbai-embed-large, 1024 dims)
- `app/services/rag.py` — pgvector cosine similarity retrieval against `paper_embeddings`
- `app/services/rag_prompt.py` — prompt builder injecting retrieved context as numbered [1][2] citations
- `app/tasks/embed_papers.py` — idempotent Celery batch task, `EMBED_BATCH_SIZE=32`, resumable on crash

### New infrastructure (zero new containers)
- pgvector built from source in `Dockerfile.postgres` alongside Apache AGE
- New table: `paper_embeddings(paper_id, embedding vector(1024), embedded_at)`
- ivfflat index: `lists=10` (dev, ~500 rows) → `lists=1000` migration staged for after full embed

### New API
- `GET /api/v1/search?q=&top_k=&min_score=` — semantic search, returns ranked paper results
- `POST /graph/predictions/generate` — updated: now returns `sources[]` array of cited papers

### Key decisions (rationale in §4)
- Separate `paper_embeddings` table — idempotency, no ALTER on live 145K-row table
- Cosine distance (`<=>`) — mxbai-embed-large trained for cosine
- ivfflat over hnsw — faster build, sufficient recall at 145K; revisit at 10M+
- pgvector over Qdrant/Milvus/Weaviate — zero new containers, sufficient at this scale
- Dual config files: `.env` (secrets, gitignored) + `.env.params` (tunable params, committed)
- `ollama_model` and `ollama_predict_model` are required Fields — `.env.params` is single source of truth
- `OLLAMA_PREDICT_TIMEOUT_SECONDS=300` separate from `OLLAMA_REQUEST_TIMEOUT_SECONDS=120`
- `PREDICT_TOP_SIGNALS=20` — limits signals fed to prediction LLM to avoid timeout on 27B model
- Prediction API uses `analyzer.read_signals(db)` (pre-computed, fast) not `analyze(db)` (live, slow)

### Dev sequence
1. ✅ Verify/install pgvector extension in Postgres container (built from source v0.8.0)
2. ✅ Alembic migration: `paper_embeddings` table + ivfflat index (`lists=10`)
3. ✅ `app/services/embedding.py` — Ollama `/api/embed`, `embeddings[0]` response key
4. ✅ `app/tasks/embed_papers.py` — run on paper slice, verify table populates
5. ✅ `app/services/rag.py` — cosine similarity search, `min_score` threshold
6. ✅ `GET /api/v1/search` — wired up, registered in `app/main.py`
7. ✅ `app/services/rag_prompt.py` + predictions endpoint update — RAG context injected
8. **Pending** — embed full 145K papers overnight, then apply `lists=1000` migration

### Pending (v2.4.0 follow-up)
- Embed full 145K papers: `uv run celery -A app.celery_app call app.tasks.embed_papers.embed_unprocessed_papers`
- After embed: `uv run alembic upgrade head` (applies staged `7cce8d1f124a` ivfflat lists=1000 migration)
- DB snapshot after embed: `uv run python scripts/snapshot_db.py`

### New env vars (add to .env.example)
- `EMBED_MODEL` — default: `mxbai-embed-large`
- `EMBED_BATCH_SIZE` — default: `32`
- `RAG_TOP_K` — default: `5`
- `RAG_MIN_SCORE` — default: `0.3`
- `OLLAMA_PREDICT_TIMEOUT_SECONDS` — default: `300`
- `PREDICT_TOP_SIGNALS` — default: `20`


## 16. v3.0.0 — ARIS (Agentic Research Intelligence System)

**Status: In progress**
**Plan file:** `docs/ARIS_PLAN.md`

### What ARIS adds
Simulation layer on top of existing RTT infrastructure. Does NOT replace any existing module.

- `app/simulation/` — LangGraph StateGraph debate engine, 3 persona agents, consensus tracking
- New Celery task: `app/tasks/run_simulation.py`
- New DB table: `simulation_results` (Alembic migration required)
- 2 new API endpoints: POST /graph/simulation/run, GET  /graph/simulation/results
- 2 new MCP tools: run_research_simulation, get_simulation_report
- Airflow DAG task 9: run_simulation (after predict)
- Frontend: SimulationView.vue, ConsensusChart.vue, AgentPanel.vue, simulationState.js

### New dependency
- `langgraph>=1.1.5,<1.2.0` — LangGraph StateGraph for ARIS simulation engine (resolved: 1.1.6)

### New module: app/simulation/
| File | Responsibility |
|---|---|
| `personas.py` | 3 frozen Persona dataclasses (RESEARCHER, VENTURE_CAPITALIST, POLICY_MAKER) |
| `grounding.py` | Bridges to existing `app/services/rag.py` via `get_agent_context()` |
| `consensus.py` | Pure math: `compute_consensus()`, `compute_opinion_shift()`, `extract_death_valleys()` |
| `engine.py` | LangGraph StateGraph — scatter/gather/convergence loop per direction |
| `runner.py` | `SimulationRunner.run()` — iterates directions, aggregates SimulationReport |

### Module boundary additions
| Module | Owns | Must NOT |
|---|---|---|
| `simulation/` | Agent debate logic, consensus math, LangGraph orchestration | Import from `api/`, duplicate RAG logic |
| `tasks/run_simulation.py` | Celery simulation task, DB persistence | Import from `api/` |

### Critical implementation notes
- `_call_persona` must pass `"think": false` in Ollama payload — required for qwen3.5:27b JSON-only output
- `asyncio.run()` inside Celery task is safe with default prefork pool — do NOT use gevent/eventlet
- `simulation_context` param in `PredictionSynthesizer.synthesize()` is `None` default — existing callers unchanged
- Internal `_build_prompt` call on line ~112 must also receive `simulation_context` (4th positional arg)
- `prediction_report_id` FK uses `SET NULL` on delete (not CASCADE)

### New env vars (add to .env.params)
- `SIMULATION_RAG_TOP_K=5`
- `SIMULATION_RAG_MIN_SCORE=0.6`
- `SIMULATION_MAX_ROUNDS=3`

### New config fields (app/core/config.py)
- `simulation_rag_top_k: int = 5`
- `simulation_rag_min_score: float = 0.6`

## graphify

This project has a persistent knowledge graph in `graphify-out/graph.json`.

**Before answering questions about architecture, dependencies, or module relationships:**
Check `graphify-out/graph.json` if it exists. Use `/graphify query "<question>"` to traverse
the graph rather than re-reading all source files from scratch.

**After modifying code files:**
Run `/graphify . --update` to incrementally re-extract only the changed files and merge them
into the existing graph. Code-only changes skip the LLM step (AST-only, fast).

**To rebuild from scratch:**
```bash
/graphify .
```

**To explore the graph interactively:**
Open `graphify-out/graph.html` in a browser, or run `/graphify query "<question>"` in Claude Code.
- `simulation_max_rounds: int = 3`

## 17. Track 0 — Data integrity repair (2026-07-31)

**Status: complete except concept deduplication.**
Full analysis in `docs/PREDICTION_ENGINE_PLAN.md` §2 and §7.

### The relational concept tables replace AGE CO_OCCURS_WITH

AGE stores labels as ordinary Postgres tables in the `research_graph` schema, so
co-occurrence is a self-join, not a per-paper cypher walk. Two new tables:

```sql
concept_mentions (arxiv_id, concept_raw, concept_key, published_at)   -- 2,175,578 rows
concept_cooccurrence (concept_a, concept_b, weight, computed_at)      --   713,680 rows
```

`app/graph/concept_materializer.py` rebuilds both — 51 s total, versus ~28 h for the old
script covering 43% of the corpus. Both stages DELETE-then-INSERT, so re-running is
idempotent. Run via `uv run python scripts/rebuild_concept_graph.py`.

### Velocity moved off keyword_counts

`app/analytics/velocity_tracker.py` now reads `concept_mentions` joined to
`published_at`, with the maths extracted to `app/analytics/concept_series.py`. Four
defects fixed: the `ANY(:tokens)` TF-IDF match, the incomplete trailing bucket, missing
zero-fill, and stale rows surviving across runs.

### Things that will bite you

- **`method one` appears in 10,564 papers** — the extractor copies literal example values
  out of its own prompt schema (also `concept one`, `concept two`). Filter these before
  trusting any concept ranking. Same failure mode as `"time_horizon_months": 12`.
- **Dataset strings are descriptions far more often than names.** All four values in
  `paper_extractions` are paraphrases ("Real-World E-commerce Platforms"), which is what
  made the retracted "+144% dataset recovery" figure look real — it counted strings.
  `app/graph/extractors/dataset_validator.py` rejects them deterministically (collective
  tail / leading vagueness / wholly generic vocabulary), exposed as `coerce_datasets`.
  **Apply it at consumption, never in `_parse`** — the archive must stay verbatim, since
  a deterministic filter can be re-applied to unfiltered rows but nothing recovers a
  string that was never recorded, and re-extraction costs 222.6 h. Concepts and methods
  are NOT filtered by it — "Benchmark Datasets" is a fine concept and a useless dataset.
- **Both extractor paths now share `coerce_list`.** `app/graph/entity_extractor.py`
  (the one the Airflow DAG imports) had its own copy with no placeholder filter and no
  surrogate stripping, so scheduled ingestion was still writing `method one`. The
  duplicate is gone; `app/graph/extractors/base.py` owns both helpers, and they are
  public because two modules use them.
- **86.5% of extracted concepts are singletons** (982,884 of 1,136,239). Always apply a
  mention floor; `min_mentions=10` leaves 18,650.
- **Do NOT use `mean(diffs(x))` as a trend estimator.** It telescopes to
  `(x[-1] - x[0])/(n-1)` — it reads only the endpoints while looking like an average.
  Use `_slope` (least squares) in `concept_series.py`.
- **Do NOT threshold a trend label with an absolute epsilon.** A `1e-9` dead-band on a
  noisy second derivative made "stable" unreachable. `_classify` uses a scale-relative
  dead-band instead.
- **Do NOT run `alembic revision --autogenerate` and accept the output blindly.**
  `paper_embeddings` has no SQLAlchemy model, so autogenerate emits
  `op.drop_table('paper_embeddings')`. See migration `978492d12796`.
- **Score tables are now full-replace, not upsert** — both `velocity_scores` and
  `bridge_node_scores`. Stale rows skewed GraphAnalyzer's min-max normalisation.
