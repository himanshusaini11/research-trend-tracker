# ARIS / RTT v3.0.0 — Implementation Plan

---

## Dependency & Schema Audit

### What the engine actually has to work with

`PredictionReport` in `app/graph/schemas.py` provides:
- `emerging_directions: list[EmergingDirection]` — each has `direction: str`, `reasoning: str`, `confidence: Literal[...]`
- No `topic` field — use `direction` as the search query and the caller-provided `topic_context` for framing
- `app/graph/schemas.py` already imports `PaperResult` from `app/services/rag` — no circular import risk

### Import constraints found

- `app/celery_app.py` uses sync Celery + `asyncio.run()` pattern — simulation task follows identically
- `PredictionSynthesizer.synthesize()` is already async, all call sites pass only positional args — `simulation_context=None` default is invisible to them
- `langgraph` is not in `pyproject.toml` yet — must be added before any `app/simulation/` import

---

## Execution Order (zero backtracking)

---

## Step 1 — `pyproject.toml`

Two changes only:

```toml
version = "3.0.0"

dependencies = [
    ...
    "langgraph>=1.1.5,<1.2.0",
]
```

Run: `uv add "langgraph>=1.1.5,<1.2.0" && uv lock`

> **Version pin note:** Use `>=1.1.5,<1.2.0` — langchain>=1.2.12 (already in the project) 
> transitively requires langgraph>=1.1.1,<1.2.0. The StateGraph, add_conditional_edges dict 
> form, .compile(), and ainvoke APIs used in this plan are all stable in 1.1.x. 
> Resolved to langgraph==1.1.6.

---

## Step 2 — Append to `app/graph/schemas.py`

No existing lines change. Append after `ArchivedReport`:

```python
# ---------------------------------------------------------------------------
# Simulation / ARIS schemas (v3.0.0)
# ---------------------------------------------------------------------------

class AgentPersona(BaseModel):
    name: str
    role: Literal["researcher", "venture_capitalist", "policy_maker"]
    skepticism: Literal["high", "medium", "low"]
    temperature: float


class AgentOpinion(BaseModel):
    persona: str
    direction: str
    adoption_likelihood: Literal["high", "medium", "low"]
    reasoning: str
    key_concerns: list[str]
    key_enablers: list[str]
    confidence_score: float          # 0.0–1.0


class SimulationRound(BaseModel):
    round_number: int
    opinions: list[AgentOpinion]
    consensus_score: float           # 0.0–1.0
    opinion_shift: float             # avg delta from previous round


class AdoptionReport(BaseModel):
    direction: str
    rounds: list[SimulationRound]
    final_consensus: float
    consensus_reached: bool
    death_valleys: list[str]         # shared concerns across 2+ agents
    adoption_verdict: Literal["likely", "contested", "unlikely"]


class SimulationReport(BaseModel):
    topic_context: str
    prediction_report_id: uuid.UUID | None
    adoption_reports: list[AdoptionReport]
    overall_simulation_confidence: Literal["high", "medium", "low"]
    model_name: str
    generated_at: datetime
    duration_seconds: float


class SimulationRequest(BaseModel):
    topic_context: str = "AI/ML research"
    prediction_report_id: uuid.UUID | None = None
    max_rounds: int = 3
```

---

## Step 3 — Append to `app/core/models.py`

Append `SimulationResultRow` after `PredictionReportRow`:

```python
class SimulationResultRow(Base):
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
```

---

## Step 4 — Alembic Migration

Run: `uv run alembic revision --autogenerate -m "add_simulation_results_table"`

The generated migration must produce this SQL:

```sql
-- upgrade
CREATE TABLE simulation_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    prediction_report_id UUID REFERENCES prediction_reports(id) ON DELETE SET NULL,
    topic_context TEXT NOT NULL,
    simulation_config JSONB NOT NULL,
    results JSONB NOT NULL,
    model_name VARCHAR(128) NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    duration_seconds DOUBLE PRECISION NOT NULL
);
CREATE INDEX ix_simulation_results_topic_context ON simulation_results (topic_context);
CREATE INDEX ix_simulation_results_generated_at ON simulation_results (generated_at);
CREATE INDEX ix_simulation_results_prediction_report_id ON simulation_results (prediction_report_id);

-- downgrade
DROP TABLE simulation_results;
```

Run: `uv run alembic upgrade head`

**Verify:** `uv run pytest` — existing suite must still pass before proceeding.

---

## Step 5 — `app/simulation/` package (6 new files)

### 5a. `app/simulation/__init__.py`

Empty package marker.

### 5b. `app/simulation/personas.py`

```python
from __future__ import annotations
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Persona:
    name: str
    role: Literal["researcher", "venture_capitalist", "policy_maker"]
    skepticism: Literal["high", "medium", "low"]
    temperature: float
    system_prompt: str


RESEARCHER = Persona(
    name="researcher", role="researcher", skepticism="high", temperature=0.3,
    system_prompt=(
        "You are a senior academic researcher evaluating emerging research directions. "
        "Apply rigorous scientific scrutiny. Challenge methodological assumptions and "
        "consider reproducibility, peer-review status, and citation depth. "
        "Output ONLY valid JSON matching the specified schema. No prose outside JSON."
    ),
)

VENTURE_CAPITALIST = Persona(
    name="venture_capitalist", role="venture_capitalist", skepticism="medium", temperature=0.5,
    system_prompt=(
        "You are a technology venture capitalist evaluating research directions for "
        "commercial potential and market timing. Weigh IP moats, team talent signals, "
        "time-to-product, and competitive landscape. "
        "Output ONLY valid JSON matching the specified schema. No prose outside JSON."
    ),
)

POLICY_MAKER = Persona(
    name="policy_maker", role="policy_maker", skepticism="medium", temperature=0.4,
    system_prompt=(
        "You are a government science policy advisor evaluating research directions for "
        "societal impact, ethical risks, regulatory readiness, and public funding "
        "justification. Consider dual-use concerns and equity of access. "
        "Output ONLY valid JSON matching the specified schema. No prose outside JSON."
    ),
)

ALL_PERSONAS: list[Persona] = [RESEARCHER, VENTURE_CAPITALIST, POLICY_MAKER]
```

### 5c. `app/simulation/grounding.py`

Calls existing `get_context_for_text` from `app/services/rag`. Falls back to `[]` on any error so the simulation is never blocked.

```python
async def get_agent_context(
    direction: str, topic_context: str, db: AsyncSession,
    top_k: int = 5, min_score: float = 0.6,
) -> list[PaperResult]:
    query = f"{topic_context}: {direction}"
    try:
        return await get_context_for_text(text_query=query, top_k=top_k, min_score=min_score, db=db)
    except Exception as exc:
        log.warning("simulation_grounding_failed", error=str(exc))
        return []
```

> **Note:** `min_score=0.6` (lower than app default 0.7) for broader simulation context. Add `SIMULATION_RAG_MIN_SCORE=0.6` and `SIMULATION_RAG_TOP_K=5` to `.env.params`.

### 5d. `app/simulation/consensus.py`

```python
_LIKELIHOOD_MAP = {"high": 1.0, "medium": 0.5, "low": 0.0}

def compute_consensus(opinions: list[AgentOpinion]) -> float:
    """Variance-based 0.0–1.0 score. Low variance = high consensus."""
    if len(opinions) < 2:
        return 1.0
    values = [_LIKELIHOOD_MAP[o.adoption_likelihood] for o in opinions]
    var = statistics.variance(values)
    max_var = statistics.variance([0.0, 0.5, 1.0])   # 0.25
    return round(max(0.0, 1.0 - var / max_var), 4)

def compute_opinion_shift(prev: list[AgentOpinion], curr: list[AgentOpinion]) -> float:
    """Avg absolute delta per persona between rounds."""
    ...

def extract_death_valleys(opinions: list[AgentOpinion]) -> list[str]:
    """Concerns that appear in 2+ agent opinions (deduplicated)."""
    ...

def verdict_from_consensus(consensus: float) -> str:
    if consensus >= 0.75: return "likely"
    if consensus >= 0.45: return "contested"
    return "unlikely"
```

### 5e. `app/simulation/engine.py`

LangGraph `StateGraph` for one emerging direction.

**`SimulationState` TypedDict:**

```python
class SimulationState(TypedDict):
    direction: str
    topic_context: str
    rag_context: list[PaperResult]
    current_round: int
    max_rounds: int
    opinions: list[AgentOpinion]        # current round
    all_rounds: list[SimulationRound]   # history
    consensus_reached: bool
    final_report: AdoptionReport | None
```

**Flow:**

```
entry → scatter_node → gather_node → convergence_router
                                          ↓ "loop"
                                       loop_node → scatter_node (loop back)
                                          ↓ "synthesize"
                                       synthesize_node → END
```

- **scatter:** `asyncio.gather(*[_call_persona(p, ...) for p in ALL_PERSONAS])`, filters `None`
- **gather:** `compute_consensus` + `compute_opinion_shift`, appends `SimulationRound`, sets `consensus_reached = score > 0.8`
- **convergence_router:** returns `"synthesize"` if `consensus_reached OR current_round >= max_rounds`, else `"loop"`
- **loop:** increments `current_round`
- **synthesize:** builds `AdoptionReport` via `extract_death_valleys` + `verdict_from_consensus`

`_call_persona` calls `{ollama_url}/api/generate` with `{"model": ..., "prompt": ..., "stream": false, "think": false, "system": persona.system_prompt}`, parses JSON response, validates as `AgentOpinion`.

Graph compiled once at module level: `_compiled_graph = build_simulation_graph().compile()`

**Public API:** `async def run_direction_simulation(direction, topic_context, rag_context, max_rounds=3) -> AdoptionReport`

### 5f. `app/simulation/runner.py`

```python
class SimulationRunner:
    async def run(
        self, prediction_report: PredictionReport, topic_context: str,
        db: AsyncSession, prediction_report_id: str | None = None,
    ) -> SimulationReport:
        # For each emerging_direction:
        #   1. get_agent_context(direction, topic_context, db)
        #   2. run_direction_simulation(direction, topic_context, rag_context, max_rounds)
        #   3. append AdoptionReport or log warning and continue
        # Aggregate into SimulationReport with overall_confidence from avg consensus
```

---

## Step 6 — `app/tasks/run_simulation.py`

New Celery task. Pattern matches `embed_papers.py`:

```python
@celery_app.task(name="app.tasks.run_simulation.run_simulation_task", bind=True, max_retries=2)
def run_simulation_task(self, prediction_report_dict, topic_context, prediction_report_id=None, max_rounds=3):
    # 1. PredictionReport.model_validate(prediction_report_dict)
    # 2. asyncio.run(SimulationRunner().run(...)) with AsyncSessionLocal
    # 3. Persist to simulation_results via sync Session + get_sync_engine()
    #    using text() INSERT (same pattern as embed_papers.py)
    # 4. Return {"status": "complete", "directions": len(adoption_reports)}
```

> The `results` column receives `json.loads(sim_report.model_dump_json())` (dict, cast to JSONB by `CAST(:results AS jsonb)` in the raw SQL).

---

## Step 7 — `app/celery_app.py`

Add one line to `include`:

```python
"app.tasks.run_simulation",
```

---

## Step 8 — `app/graph/prediction_synthesizer.py`

Three additive changes:

1. Add `SimulationReport` to the existing import from `app.graph.schemas`
2. Add `simulation_context: SimulationReport | None = None` to `synthesize()` and `_build_prompt()` signatures
3. Also update the internal call on line ~112: `self._build_prompt(signals, topic_context, sources, simulation_context)`
4. In `_build_prompt`, prepend a `sim_block` before `context_block`:

```python
sim_block = ""
if simulation_context:
    summaries = [
        f"- {ar.direction}: consensus={ar.final_consensus:.2f}, verdict={ar.adoption_verdict}"
        for ar in simulation_context.adoption_reports
    ]
    sim_block = "## Agent Consensus Summary\n" + "\n".join(summaries) + "\n\n"
return sim_block + context_block + _USER_PROMPT_TEMPLATE.format(...)
```

Existing callers in `graph.py` (line ~181) and the Airflow DAG receive `None` silently — no behavioral change.

---

## Step 9 — `app/api/routers/graph.py`

Append two endpoints (no existing lines changed).

New imports:
```python
from app.core.models import SimulationResultRow
from app.graph.schemas import SimulationReport, SimulationRequest
```

- `POST /simulation/run` — loads the prediction report by `prediction_report_id` or most recent by `topic_context`, dispatches `run_simulation_task.delay(...)`, returns `{"job_id": task.id}`
- `GET /simulation/results` — queries `SimulationResultRow` ordered by `generated_at desc`. Parameters: `topic_context`, `limit` (1–20, default 5)

Both endpoints: auth via `get_current_user`, rate limiting via `get_rate_limiter` keyed on `sub`.

> **Implementation note:** Endpoints were present in the file but the running container had been
> built before this step was applied. A `docker compose build app && docker compose up -d app`
> was required to make them live. Verified via
> `curl http://localhost:8000/openapi.json | python -c "import json,sys; d=json.load(sys.stdin); [print(p) for p in d['paths']]"`
> — both `/graph/simulation/run` and `/graph/simulation/results` confirmed present.

---

## Step 10 — Airflow DAG

Add `run_simulation` Python function + `t_simulate` operator. Append to `with DAG(...)` block:

```python
t_simulate = PythonOperator(
    task_id="run_simulation",
    python_callable=run_simulation,
    retries=1,
    retry_delay=timedelta(minutes=10),
)

# Updated chain:
t_fetch >> t_index >> t_write >> [t_embed, t_semantic] >> t_graph >> t_analyze >> t_predict >> t_simulate
```

The `run_simulation` function loads the most recent `PredictionReportRow` for the topic context, runs `SimulationRunner`, persists `SimulationResultRow`. Uses a single `AsyncSessionLocal` session forwarded to both DB load and `runner.run()`.

---

## Step 11 — `app/mcp_server/tools.py`

Append two `@mcp.tool()` functions:

- `run_research_simulation(topic_context, max_rounds)` — loads most recent prediction report, dispatches Celery task, returns `{"job_id": ..., "status": "queued"}`
- `get_simulation_report(topic_context)` — queries most recent `SimulationResultRow`, returns `results` dict

---

## Step 12 — Frontend (7 files)

| File | Type | Key details |
|---|---|---|
| `frontend/src/stores/simulationState.js` | New Pinia store | `running`, `jobId`, `result`, `error`; `runSimulation()` dispatches + starts 5s polling; `reset()` |
| `frontend/src/services/api.js` | Append 2 methods | `runSimulation(topicContext, maxRounds)` → POST; `getSimulationResults(topicContext, limit)` → GET |
| `frontend/src/components/ConsensusChart.vue` | New D3 chart | Line chart: rounds (x) vs consensus_score (y, %). D3 margin convention, `d3.scaleLinear`, SVG append. Check `package.json` for d3 dependency first; add `"d3": "^7.0.0"` if missing. |
| `frontend/src/components/AgentPanel.vue` | New component | Persona badge (blue=researcher, green=VC, purple=policy), expandable reasoning + concerns + enablers |
| `frontend/src/views/SimulationView.vue` | New view | Topic input + round selector + Run button; spinner while `store.running`; per-direction `ConsensusChart` + `AgentPanel` list + death valleys |
| `frontend/src/router/index.js` | Add 1 route | `{ path: 'simulation', component: () => import('../views/SimulationView.vue') }` in dashboard children |
| `.env.params` | Append 3 lines | `SIMULATION_RAG_TOP_K=5`, `SIMULATION_RAG_MIN_SCORE=0.6`, `SIMULATION_MAX_ROUNDS=3` |

---

## Step 13 — Unit Tests (3 new files)

| File | Tests |
|---|---|
| `tests/unit/test_simulation_personas.py` | 4 tests: count, temperatures, skepticism, system prompts non-empty and contain `"JSON"` |
| `tests/unit/test_simulation_consensus.py` | 7 tests: full consensus, zero consensus, no-op shift, full flip, death valley dedup, single-opinion edge, verdict mapping |
| `tests/unit/test_simulation_engine.py` | 5 tests: scatter calls 3 personas, scatter filters None, gather records round + consensus, loop increments round, synthesize produces `AdoptionReport` — all via `patch("app.simulation.engine._call_persona", AsyncMock(...))` |

---

## Step 14 — Integration Tests (2 new files)

| File | Tests |
|---|---|
| `tests/integration/test_simulation_api.py` | `POST /run` → 200 with `job_id`; `POST /run` → 404 for unknown topic; `GET /results` → 200 empty list; unauthenticated → 401 |
| `tests/integration/test_simulation_pipeline.py` | `SimulationRunner.run()` produces `SimulationReport` with 3 adoption reports; runner tolerates per-direction failures (continues) |

Both mock `_call_persona` and `get_context_for_text`. Use testcontainers Postgres (existing fixture pattern).

---

## Step 15 — `app/core/config.py` (recommended)

Add 4 fields so `.env.params` drives `SimulationRunner` without hardcoded defaults:

```python
ollama_simulation_model: str = Field(..., description="Ollama model for ARIS simulation agents — set in .env.params")
simulation_rag_top_k: int = 5
simulation_rag_min_score: float = 0.6
simulation_max_rounds: int = 3
```

`ollama_simulation_model` is required (no default) — set via `OLLAMA_SIMULATION_MODEL` in `.env.params`.
All three simulation agents in `engine.py` use `settings.ollama_simulation_model` and `settings.ollama_url` directly.
No `os.environ.get()` calls — settings is the single source of truth.

Wire into `SimulationRunner.__init__` defaults: `settings.simulation_rag_top_k`, etc.

---

## Complete File Index

### New files (17)

| File | Phase | Purpose |
|---|---|---|
| `app/simulation/__init__.py` | 5 | Package marker |
| `app/simulation/personas.py` | 5 | 3 persona definitions + system prompts |
| `app/simulation/grounding.py` | 5 | Bridge to existing GraphRAG |
| `app/simulation/consensus.py` | 5 | Opinion aggregation math |
| `app/simulation/engine.py` | 5 | LangGraph state machine |
| `app/simulation/runner.py` | 5 | High-level simulation API |
| `app/tasks/run_simulation.py` | 6 | Celery background task |
| `alembic/versions/<hash>_add_simulation_results_table.py` | 4 | DB migration |
| `tests/unit/test_simulation_personas.py` | 13 | Persona unit tests |
| `tests/unit/test_simulation_consensus.py` | 13 | Consensus math unit tests |
| `tests/unit/test_simulation_engine.py` | 13 | Engine state machine unit tests |
| `tests/integration/test_simulation_api.py` | 14 | API integration tests |
| `tests/integration/test_simulation_pipeline.py` | 14 | Pipeline integration tests |
| `frontend/src/stores/simulationState.js` | 12 | Pinia store |
| `frontend/src/components/ConsensusChart.vue` | 12 | D3.js consensus chart |
| `frontend/src/components/AgentPanel.vue` | 12 | Agent opinion cards |
| `frontend/src/views/SimulationView.vue` | 12 | Simulation results view |

### Modified files (10, additive only)

| File | Step | Change |
|---|---|---|
| `pyproject.toml` | 1 | Version → 3.0.0, add `langgraph` |
| `app/graph/schemas.py` | 2 | Append simulation schemas |
| `app/core/models.py` | 3 | Add `SimulationResultRow` |
| `app/celery_app.py` | 7 | Add `run_simulation` to include list |
| `app/graph/prediction_synthesizer.py` | 8 | Add optional `simulation_context` param |
| `app/api/routers/graph.py` | 9 | Add 2 simulation endpoints |
| `app/mcp_server/tools.py` | 11 | Add 2 simulation MCP tools |
| `airflow/dags/arxiv_ingestion_dag.py` | 10 | Add `t_simulate` task 9 |
| `frontend/src/router/index.js` | 12 | Add `/simulation` route |
| `frontend/src/services/api.js` | 12 | Append 2 API methods |

### Unchanged

Everything else — ingestion, graph pipeline, analytics, auth, rate limiting, health checks, Streamlit dashboard, all existing tests.

---

## Key Risk Flags

1. **LangGraph + Celery prefork** — `asyncio.run()` inside Celery is safe with the default prefork pool. Would break with gevent/eventlet workers. Verify `CELERY_WORKER_POOL` is not set in `.env`.
2. **FK delete behaviour** — `prediction_report_id` FK is `SET NULL` (not `CASCADE`) — simulation results survive prediction report deletion.
3. **`think: false` in Ollama payload** — required for `qwen3.5:27b` to suppress chain-of-thought and return clean JSON only. Missing this flag will cause JSON parse failures.
4. **D3.js in `ConsensusChart.vue`** — check `frontend/package.json` before implementing; add `"d3": "^7.0.0"` if absent.
5. **`_build_prompt` sim_block placement** — must be prepended before `context_block` so agent consensus anchors the prompt top.
6. **DAG Task 9 retries** — set to `retries=1`, `retry_delay=10min` (not `retries=3`) because each simulation run is expensive (~minutes); a single retry is sufficient.
7. **Internal `_build_prompt` call** — line ~112 in `prediction_synthesizer.py` calls `self._build_prompt(signals, topic_context, sources)` positionally. Must be updated to `self._build_prompt(signals, topic_context, sources, simulation_context)` when Step 8 is implemented.
8. **Ollama runs on host machine only** — Ollama is NOT containerised. It runs on the Mac Studio host (decision from v1.0.0). All Docker services reach it via `http://host.docker.internal:11434`. docker-compose.yml must never include an `ollama:` service or `ollama_data` volume. Every container that calls Ollama must have `extra_hosts: ["host.docker.internal:host-gateway"]` and `OLLAMA_URL=http://host.docker.internal:11434` in its `environment:` block. `app/simulation/engine.py` and `app/simulation/runner.py` read `OLLAMA_URL`/`OLLAMA_MODEL` via `os.environ.get()` (not the settings singleton) to ensure the forked Celery worker picks up the correct value rather than the parent-process-frozen `settings` object.