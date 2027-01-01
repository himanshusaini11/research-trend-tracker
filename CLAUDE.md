# Research Trend Tracker (RTT)

RTT ingests arXiv papers, builds a concept graph in Postgres, scores how concepts trend, and has a
local model write the results up as reports. ARIS is an experimental layer on top: three model
personas (Researcher, VC, Policymaker) debate a report and vote on it.

It is a portfolio project. The engineering is the deliverable, not the predictions.

**The code wins over every document, this file included.** If they disagree, say so and fix the
document. IDs such as C1 or H4 are open findings, explained under "Where decisions live".

## How to work here

- Propose before you change code. Push back on scope creep.
- Work on a branch and open a pull request, one per group of related findings. Only Himanshu merges
  and tags. Never push to `main` or rewrite history. This holds until the final release.
- Commits carry Himanshu's name. No AI attribution lines in commits or pull requests.
- Quote a number only if a query, a test run or a file in this repo supports it, and say which.

## Run it

Needs Docker, Python 3.12, `uv`, Node, and Ollama running on the host.

```bash
uv sync                                       # installs Python 3.12, pinned in .python-version
cp .env.example .env                          # then set POSTGRES_PASSWORD and JWT_SECRET; it shows how
docker compose up -d postgres redis           # the first build compiles Apache AGE and pgvector
uv run alembic upgrade head
uv run uvicorn app.main:app --reload          # http://localhost:8000/docs
uv run celery -A app.celery_app worker --concurrency=2   # uploads and ARIS need this
cd frontend && npm ci && npm run dev          # http://localhost:5173
```

MCP server: `uv run python -m app.mcp_server.server`.

To fill the graph, order matters: extract, rebuild the concept tables, then score. On a small
new database only:

```bash
uv run python scripts/backfill_historical.py --start-date 2024-11-04 --end-date 2024-12-30 \
  --categories cs.NE --no-semantic
uv run python scripts/run_graph_pipeline.py --skip-analysis --skip-prediction
uv run python scripts/rebuild_concept_graph.py --min-mentions 2    # the full corpus uses 10
uv run python scripts/run_graph_pipeline.py --skip-extraction --skip-prediction
```

Don't shorten this with `--limit`. It takes the papers stored first, which are the newest, and
velocity needs several whole weeks.

## Test it

```bash
uv run pytest tests/unit                      # a few of these need Docker too
uv run pytest tests/ --cov=app                # needs Docker; POSTGRES_PASSWORD and JWT_SECRET must be set
uv run ruff check app/ tests/
uv run mypy app/ --ignore-missing-imports
```

- CI has five jobs: Lint, Test, Database, Frontend and Build Docker image. It fails below 80%
  coverage.
- Integration tests build tables with `create_all` on plain Postgres and replace the rate limiter.
  They never touch migrations, AGE, vector search or the real limiter.
- `tests/database` covers the first three, on a database built by the migrations. It runs in CI's
  Database job. Elsewhere it skips, unless `RTT_TEST_DATABASE_URL` is set. It refuses port 5432 and
  any database whose name does not end in `_test`.
- DAG tests get Airflow from `tests/airflow_stub.py`. Its module names must match the DAG imports.
- Assert one exact status code, never a list of acceptable ones.
- Write ARIS tests from the expected outcome, not from what the code returns today (C1).
- Mock every model call. There are no frontend tests.

## Settings

- `app/core/config.py` holds every setting. Secrets go in `.env`. Shared values go in the committed
  `.env.params`.
- **`.env.params` overrides `.env`** when both set a name. A real environment variable beats both.
- The four `OLLAMA_*_MODEL` settings have no default. The app won't start without them.
- The `SIMULATION_*` lines in `.env.params` do nothing. The values are fixed in the code (M2).

## Layout and boundaries

One codebase with hard import rules. All of `app/` may import `core/`.

| Module | Owns | May also import |
|---|---|---|
| `core/` | config, database, models, auth, rate limiter, logging, metrics | nothing else in `app/` |
| `ingestion/` | arXiv and Semantic Scholar clients, keyword counts | nothing else |
| `analytics/` | trends, velocity, the series maths | `graph/schemas.py` |
| `graph/` | extraction, AGE graph, concept tables, centrality, reports | `analytics/`, `services/` |
| `services/` | embeddings and vector search | nothing else |
| `summarizer/` | the weekly summary chain; knows nothing about the database | nothing else |
| `simulation/` | ARIS personas, debate, verdict | `graph/schemas.py`, `services/` |
| `tasks/` | Celery tasks; must not import `api/` | `graph/`, `services/`, `simulation/` |
| `api/` | routes, login and limits; no business logic | `analytics/`, `graph/`, `services/`, `summarizer/`, `tasks/` |
| `mcp_server/` | MCP tools; reuses other modules, never copies their logic | `analytics/`, `summarizer/`, `tasks/` |

Outside `app/`: `airflow/dags/` only orchestrates, `scripts/` holds the manual pipeline, and
`frontend/` is Vue 3, Vite, Tailwind and D3. All API calls go through `frontend/src/services/api.js`,
except concept chat, which calls Ollama from the browser (M3).

## Coding rules

- `uv` only, never `pip`. Run Python as `uv run python`.
- Type hints on every function. Pydantic v2 for schemas, SQLAlchemy 2.0 `mapped_column` for models.
- `async` for database and HTTP work, except in Celery tasks, which write through a sync session.
- Raise the typed errors in `app/core/exceptions.py`. A failed model call is an error, never a
  placeholder result (C2, C3 and H12 break this today).
- Log with `get_logger` from `app/core/logger.py`. No `print()` in `app/`.
- Every new route needs `get_current_user`. Only health, metrics, register, login and the demo token
  go without. Demo tokens may only read. New routes that query the corpus or call a model also check
  the rate limiter.
- Register routers and middleware in `app/main.py`.
- Send `"think": False` to Ollama whenever you expect JSON back. Reasoning text breaks the parsing.
- Match an array column with `category == any_(Paper.categories)`, not `.contains()`.

## Data traps

- **Read every autogenerated migration before you run it.** `paper_embeddings`, `concept_embeddings`
  and `concept_aliases` have no model, so Alembic tries to drop them.
- `concept_mentions` and `concept_cooccurrence` are the source of truth for concepts. Centrality
  still reads the old `CO_OCCURS_WITH` graph edges (H1).
- `normalize_concept_key` in Python and `_CONCEPT_KEY_SQL` in SQL must give the same result.
- Rebuilds and scoring replace the whole table on purpose. Upserts left stale rows that skewed scores.
- Concept rankings need a floor on mentions, since most concepts appear in one paper. They must also
  skip values the model copied from its prompt, such as "method one" (`is_placeholder`).
- Dataset names are stored as the model gave them. Clean them with `coerce_datasets` when you read.
- For a trend, use `_slope`. The mean of the differences only looks at the first and last points.
- AGE code changes `search_path`, and pooled connections keep the change (M9).
- A Celery task that calls `asyncio.run` can't reuse the shared async engine. Its connections belong
  to an earlier event loop, so later runs in the same worker fail (H13).
- After a restore, run `scripts/restore_db.py`, or every AGE (`cypher()`) query fails.
- `scripts/snapshot_db.py` is not a full backup. It saves four tables.

## Never do

- Never run `docker compose up --remove-orphans`. It removes the Airflow containers.
- Never re-run ingestion, extraction or embedding on the main database. Extraction alone is
  estimated at 222.6 hours.
- Never switch on the Airflow DAGs. Both are set to `@daily`, and the demo uses fixed data.
- Never run `scripts/build_cooccurrence.py`. `rebuild_concept_graph.py` replaced it.
- Never put Ollama in a container. Containers reach it at `http://host.docker.internal:11434`.
- Never commit secrets, `node_modules` or build output.
- Never claim prediction accuracy, validated forecasting, commercial viability or novelty, anywhere.
- Never show an ARIS verdict without saying it is heuristic and has no ground truth. Don't quote or
  screenshot ARIS output until C1 to C4 are fixed.

## Settled decisions, do not reopen

- `qwen3.5:27b` writes reports, summaries and chat. `gemma4:e4b` runs ARIS and extraction, for speed.
- Existing pages get repairs and restyling only. The one new page is "System status", with real data.
- Vue stays. Grafana is gone (M4). Streamlit and API key login are being removed (D-13, H5).
- For design work, use the `unslop` skill. Use `hallmark` only to audit a finished page. **RTT shows
  real data only**, which overrides any skill that suggests plausible numbers.
- The app is called "Research Trend Tracker" everywhere, not "Aletheia" (D-11).
- No held-out accuracy test and no daily pipeline. Both are stated limitations.

## Where decisions live

- [RTT spec](https://claude.ai/artifact/BreRBuzWwzzow5LDWp77sF): requirements, allowed claims, decisions
  (D-1 onward). Frozen December 29, 2026. The link is private to Himanshu.
- `RTT_AUDIT.md`, in the Claude project files, not in this repo: findings C1 to C4, H1 to H8, M1 to
  M11 and L1 to L4. C5, C6 and H9 onward were found later and are in the spec.
- `docs/ARIS_PLAN.md` and `docs/PREDICTION_ENGINE_PLAN.md` are design history. Don't quote or update them.
- `README.md` has known errors until it is rewritten (L4).
