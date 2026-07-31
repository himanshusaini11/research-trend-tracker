# Prediction Engine Redesign — Plan

**Status:** Not started (Track 0 is now the blocking prerequisite)
**Created:** 2026-07-30
**Last revised:** 2026-07-30 (second independent review — Opus 5)
**Owner:** Himanshu Saini
**Scope:** additive to `app/graph/graph_analyzer.py`, `app/graph/bridge_node_detector.py`,
`app/analytics/velocity_tracker.py`, `app/graph/prediction_synthesizer.py`.
ARIS (`app/simulation/`) is a separate layer, out of scope except where noted.

> **Convention:** this file must reflect what was actually decided and actually built,
> not what was originally proposed. Same rule as `ARIS_PLAN.md`.

---

## 1. Objective

Predict which current research concepts are heading toward genuine commercial /
industrial transition — the way semiconductor research in the early 1900s led to the
1970s semiconductor industry, or lithium-ion battery research in the 1960s led to
commercial cells in the 1990s. The deliverable is a defensible signal, not a portfolio demo.

**Revised framing (see §4):** this objective, taken literally, is not measurable on the
available data. It is therefore split into two layers with deliberately different
epistemic status — one that can be genuinely fitted and validated, and one that cannot
be and must not pretend otherwise.

---

## 2. Verified assessment of the current system

Everything below was re-verified on 2026-07-30 by direct code read **and live queries
against the running Postgres/AGE instance**. Findings are marked:

- **[CONFIRMED]** — first-pass claim held up
- **[CORRECTED]** — first-pass claim was wrong or overstated
- **[NEW]** — missed by the first pass

### 2.1 Ground truth: actual system state

`CLAUDE.md` §14 is badly stale. Measured values as of 2026-07-30:

| Quantity | `CLAUDE.md` says | Actually measured |
|---|---|---|
| Papers | 144,997 | **337,325** (2022-01-01 → 2026-07-20) |
| Concept nodes | 200 | **1,206,519** |
| MENTIONS edges | 564,664 | **1,687,985** |
| CO_OCCURS_WITH edges | 1,776,850 | **7,451,886** |
| `paper_authors` rows | "data already exists" | **0** |
| `paper_citations` rows | — | **0** |
| `paper_embeddings` rows | ~2,100 | 4,900 (**1.5%** of corpus) |
| `keyword_counts` granularity | "weekly" | **monthly, 55 buckets total** |

`CLAUDE.md` §14 should be corrected as part of Track 0.

### 2.2 [NEW] The co-occurrence graph ends on 2024-12-31

This is the most severe defect in the system and it was not in the first-pass review.

```
year   papers    cooc_done   graph_done
2022    44,990     44,990      44,990
2023    48,278     48,278      48,278
2024    51,729     51,729      51,729
2025   114,324          0     114,324
2026    78,004          0      78,004
```

`scripts/build_cooccurrence.py` has never been run for the 192,328 papers published
since 2025-01-01. Betweenness centrality — the 0.6-weighted term in the composite
score — is computed on a graph that contains **no paper newer than 2024**, i.e. 57% of
the corpus and 100% of the last 19 months are invisible to it.

**Consequence:** the system is structurally incapable of surfacing any concept that
emerged in the last 19 months. Every "emerging direction" it has ever produced was
derived from a graph that could not contain emerging directions. This alone invalidates
all 32 archived `prediction_reports`.

### 2.3 [NEW] The velocity signal is a partial-period truncation artifact

`keyword_counts.window_date` holds **month-start timestamps** (55 distinct values,
2022-01 → 2026-07). `date_trunc('week', window_date)` in `_WEEKLY_COUNTS_SQL` is
therefore a no-op relabelling: "weekly counts" are monthly counts, and
`VelocityResult.weeks_of_data` counts months (measured avg: 48.6).

The final bucket, 2026-07, is **partial** — papers stop at 2026-07-20, and it holds
42,665 rows against a ~65–78k monthly norm. Because `velocity = counts[-1] - counts[-2]`,
every concept's headline velocity is dominated by that truncation.

Reproduced exactly against the live DB for "Large Language Models":

```
2026-06-29 (=Jul bucket, partial):  3,921
2026-06-01 (=Jun bucket, full):     7,447
                       velocity  = 3,921 − 7,447 = −3,526
stored velocity_scores row:        −3,526   trend = "decelerating"
```

**One of the fastest-growing concepts in AI is stored as decelerating.** Corpus-wide:
242 concepts decelerating, 176 stable, **18 accelerating** — the distribution is an
artifact, not a measurement.

### 2.4 Component-level findings

| Component | File | Status | Finding |
|---|---|---|---|
| Co-occurrence weights | `relation_builder.py:154` | **[CONFIRMED]** | `MERGE (c1)-[:CO_OCCURS_WITH]->(c2)` carries no count/weight property |
| Duplicate edges | `relation_builder.py:154` | **[NEW]** | MERGE is **not** idempotent in practice. "Deep Learning" has 10,208 outgoing edges to 8,230 distinct neighbours — **~24% parallel duplicates**. Edge count inflated 4.2× (1.78M → 7.45M) with **zero new papers** processed, i.e. multiplicity tracks *re-run count*, not co-occurrence. **Track 2's original "weight by MERGE increment" proposal would have weighted the graph by how many times a script was re-run.** |
| Directed vs undirected | `bridge_node_detector.py:67` | **[CORRECTED]** | `nx.DiGraph` is used, but reciprocal edges *are* materialised (verified: fwd=2, rev=2 for Deep Learning↔Transformer), so the digraph is already effectively symmetric. Switching to `nx.Graph` is a **memory/clarity win (~2× fewer edges), not an accuracy fix** — rankings change only by a constant normalisation factor. The first pass overstated this. |
| Centrality validity | `bridge_node_detector.py:86` | **[NEW]** | `k = min(200, n)` pivots against **n = 1,206,519** nodes is a 0.017% sample. Individual-node betweenness estimates at that ratio are noise beyond the top handful. |
| Centrality *semantics* | `bridge_node_detector.py` | **[NEW]** | Measured top concepts: Deep Learning, Large Language Models, Machine Learning, Artificial Intelligence, Reinforcement Learning, Transformer, GNN, DNN. These are **generic field labels**. On a co-occurrence graph the highest-betweenness nodes are the terms that co-occur with everything — the measure is a genericness proxy with near-zero discriminative value for *emergence*. Adding weights makes this **worse**, by amplifying mega-hubs. |
| No temporal slicing | `bridge_node_detector.py` | **[CONFIRMED]** | One static snapshot; "was peripheral, became central" is invisible |
| Stale row accumulation | `bridge_node_detector.py:119` / `velocity_tracker.py:131` | **[NEW]** | Upsert-on-`concept_name`, never deleted. 436 rows across **3 distinct `computed_at` runs** persist against `graph_top_n_concepts = 200`. Concepts that dropped out of top-N keep a stale score **and still participate in min-max normalisation**. |
| Velocity math | `velocity_tracker.py:98` | **[CONFIRMED]** | Two-point diff, no smoothing, no significance test, no seasonality control |
| Velocity gaps | `velocity_tracker.py:90` | **[NEW]** | Missing periods are **not zero-filled** — the SQL returns only non-empty buckets. A concept present in 2022-03 and 2026-05 yields a "one-step" diff spanning 4 years. |
| Velocity window | `velocity_tracker.py:27` | **[NEW]** | `_WEEKLY_COUNTS_SQL` has **no time filter and no category filter** — it aggregates all history across all categories, while the prediction prompt tells the LLM these are *"signals for the past 30 days"* (`prediction_synthesizer.py:35`). The prompt's framing is false. |
| Trend labelling | `velocity_tracker.py:46` | **[CORRECTED]** | `_classify_trend` checks the **sign of the last two velocities**, so "accelerating" means "grew two periods running" — it is not acceleration. `VelocityResult.acceleration` is computed separately and then never used in the trend label. |
| Token matching | `velocity_tracker.py:32` | **[CONFIRMED]** | `keyword = ANY(:tokens)` is an OR + `SUM(count)`, so "Large Language Models" sums the independent corpus counts of `large`, `language`, `models`. Confirmed still unfixed. |
| Composite weights | `graph_analyzer.py:84,142,193` | **[CONFIRMED]** | `0.6 * centrality + 0.4 * velocity`, hardcoded, never backtested — and **duplicated in three methods** |
| Normalisation | `graph_analyzer.py:24` | **[NEW]** | Min-max **within the current result set**. Scores are non-comparable across runs; the lowest member always scores exactly 0.0; a single velocity outlier flattens everything else; negative velocities are folded in so "declining fastest" and "lowest in set" are conflated. **In a backtest this leaks** — normalisation constants would be derived from the evaluation set. |
| Incomparable quantities | `graph_analyzer.py:277` | **[NEW]** | `read_signals_for_date_range` puts a raw **mention count** into the `centrality_score` field and applies the same 0.6/0.4 formula. Two different quantities, one formula, one field name. |
| Prompt example value | `prediction_synthesizer.py:55` | **[CONFIRMED]** | `"time_horizon_months": 12` is a literal in the JSON schema shown to the LLM — live copy-the-example risk, exactly as flagged |
| No join key | `prediction_synthesizer.py` / `schemas.py:73` | **[NEW]** | `PredictionReport.emerging_directions[].direction` is free text. It is **not constrained to be one of the input concepts**, so there is no key joining the quantitative signal to the prediction. Nothing downstream can be scored against a concept. |
| Shared mutable fallback | `prediction_synthesizer.py:59` | **[NEW]** | `_FALLBACK_REPORT` is a module-level Pydantic instance returned **by reference** on every error path. Minor, but any caller mutation corrupts it process-wide. |
| Signal sources | whole pipeline | **[CONFIRMED]** | 100% academic co-mention statistics. No patents, funding, affiliation, or adoption data. |

### 2.5 [CORRECTED] Track 4's premise is false

The plan stated the author-affiliation feature is "cheap: the data already exists."
It does not exist, in three independent senses:

1. **`paper_authors` has 0 rows.** So does `paper_citations`. Semantic Scholar has never
   been run at corpus scale. (`CITES` edges in the graph are therefore empty too.)
2. **There is no affiliation column.** `PaperAuthor` is `(paper_id, author_id,
   author_name, fetched_at)` — `models.py:153`. A migration is required.
3. **The client never requests affiliations.** `_FIELDS = "paperId,year,authors,
   citations,references"` (`semantic_scholar.py:34`); the `authors` subfield defaults to
   `authorId,name`, and `_parse_response` extracts only those two. `ArxivClient` does not
   parse `arxiv:affiliation` either.

Backfill cost at 337,325 papers: **~281 h anonymous** (3 s politeness delay), **~28 h**
with an API key. And Semantic Scholar's `affiliations` field is sparsely populated —
coverage must be measured on a sample of ~1,000 papers **before** committing to the run.

This inverts Track 4's internal priority. See §5, Track 4.

### 2.6 [NEW] Track 1 is not executable on the available corpus

Track 1 was declared the blocking prerequisite for everything else. As written it cannot
be run, because the corpus begins **2022-01-01**:

| Proposed backtest case | Cutoff needed | Feasible? |
|---|---|---|
| Transformers → LLM boom | ~2018–2020 | **No** — requires pre-2022 arXiv backfill |
| CNNs / AlexNet → industrial CV | ~2013–2015 | **No** — requires backfill to ~2010 |
| CRISPR | n/a | **Never** — not in the ingested cs.*/stat.ML/eess.* categories |
| mRNA vaccine platforms | n/a | **Never** — same |
| Li-ion cathode chemistry | n/a | **Never** — same |

Three of five cases are unreachable **at any cost** on this corpus. The other two require
a historical arXiv backfill the plan never mentioned. A "time machine mode" over a
2022–2026 window can only test events whose inflection is 2024–2026 — which are precisely
the events not yet resolved.

**Bottom line:** no part of this pipeline has ever been validated against a known
historical outcome, the graph it reasons over stops in 2024, and its headline velocity
number is a calendar artifact. Every number it currently produces is unfalsifiable *and*
independently known to be wrong.

---

## 3. Why the original Track 5 framing does not work

The specific risk raised for review — fitting a calibrated model on 5–10 hand-picked
labels — is real, and worse than stated.

- **Events per variable.** The standard floor for logistic regression is ~10 events per
  predictor. Track 5 listed five features (weighted centrality, smoothed velocity,
  trajectory slope, affiliation shift, patent lag), which needs ~50 positive events.
  With 5–10 you can defensibly support **zero to one** predictor. Gradient-boosted trees
  on 10 rows is noise fitting with a respectable name.
- **Effective N is lower than nominal N.** Transformers, CNNs and LLMs are not
  independent draws — they share one compute/data wave. Effective sample size is closer
  to 2–3 than to 10.
- **Censoring is mishandled.** A concept that has not commercialised *yet* is
  right-censored, not a negative. A plain classifier labels it 0 and learns "recent =
  won't commercialise" — the exact opposite of the objective.
- **A calibrated probability from 10 points is not calibrated.** Honest confidence
  intervals would span most of [0,1], at which point the model adds nothing over a
  stated prior — while *looking* like rigour. That is worse than the current toy,
  because it is a toy wearing a lab coat.

**Decision: do not fit a commercialisation classifier.** Fit only where labels are
abundant; use an explicit, unfitted, documented scorecard where they are not. §4 makes
this split concrete.

---

## 4. Revised approach — two layers, honestly separated

### Layer A — Research-attention durability *(fitted, validated, thousands of labels)*

**Target.** For concept *c* observed through month *t*: does *c* sustain elevated
mention-share through *t+H* (H = 18 or 24 months), versus fizzling out?

**Why this is the right move.**

- **Labels are abundant and automatic.** ~55 monthly buckets × the deduplicated concept
  set yields tens of thousands of (concept, origin-month) instances. No hand-picking.
- **It solves the survivorship-bias question directly.** The reviewer's concern was that
  hand-picked historical cases are all successes. Here, negatives are not curated — the
  corpus is overwhelmingly *made of* concepts that spiked and died. The negative class is
  the majority class, for free, with no selection by hindsight.
- **It is honestly named.** This is not commercialisation. It is durability of research
  attention — a genuine and necessary precondition, and the strongest thing this dataset
  can actually support.

**Model: discrete-time survival / hazard, not a plain classifier.** Expand to
(concept, period) rows and fit logistic regression on the hazard of the event, with a
time index. This is cheap, fully explainable, and — unlike Track 5's original framing —
handles right-censoring correctly. Escalate to gradient boosting only if the linear
hazard model is beaten on a held-out temporal split.

**Validation: strict temporal split, no exceptions.** Train on origin months ≤ 2024-06;
test on origins 2024-07 → 2025-01 so outcomes resolve by 2026-07. Normalisation
constants must be fitted on train only — the current min-max-over-current-set behaviour
(§2.4) is a leak and must be replaced before any of this is meaningful.

**Baselines that must be beaten, or the work is not justified:** (a) raw mention count at
*t*; (b) mention count trend over the trailing 6 months; (c) corpus-share-normalised
count. If the graph features do not beat these three, say so in the report and drop them.

### Layer B — Commercial-transition propensity *(not fitted; scorecard + falsification suite)*

- A small set of interpretable indicators, weights set **a priori** from innovation-
  economics literature, **not fitted to the historical cases**.
- Output an **index with stated uncertainty**, explicitly labelled as not a probability.
- The historical cases become a **falsification suite**, not a training set: the test is
  whether the scorecard *fails* — does it rank known successes near the bottom, or known
  failures near the top? A suite can reject the scorecard; it can never fit it.
- Revisit fitting only if the labelled set exceeds ~50 events per predictor, which
  realistically means mining external technology-forecasting datasets (§5, Track 1).

### Explicit rulings on the alternatives raised for review

| Alternative | Ruling | Rationale |
|---|---|---|
| **Survival / hazard modelling** | **Adopt — as the primary framing for both layers** | Correct shape for "when does X happen"; fixes the censoring bug latent in the original Track 5; a discrete-time hazard model is just logistic regression on person-period rows, so it costs nothing in explainability |
| **Bass / S-curve diffusion fitting** | **Adopt in a limited role — as a feature, never as the predictor** | Bass parameters are **not identifiable before the inflection point** (Van den Bulte & Lilien) — precisely when the prediction is needed. Use fitted inflection + its standard error as features, and treat **fit instability as an uncertainty signal**. Do not present S-curve extrapolations as forecasts. |
| **Graph representation learning / link prediction** | **Adopt, scoped** | Self-supervised, millions of labels, honestly validatable on a temporal split (train ≤2024, test 2025–26, report AUC and precision@k). Use it to **replace the LLM's invented `predicted_convergences`**. But it predicts *research* convergence, not commercialisation — it must not be presented as the latter. Blocked on Track 0's 2025–26 co-occurrence backfill. |
| **Betweenness centrality (status quo)** | **Drop as a headline feature** | Measured output is "Deep Learning / Machine Learning / Artificial Intelligence" — it is a genericness proxy (§2.4). Keep only if it survives the Layer A baseline test. If retained, compute it on the **deduplicated** graph with k scaled to n, and evaluate **burst/emergence measures** (e.g. Kleinberg burst detection, or change in local clustering) as replacements. |

### Negative examples for the falsification suite

The survivorship-bias concern is correct, and the fix is to name failures explicitly.
In-domain (so they appear in an arXiv corpus once backfilled): **Capsule Networks**,
**Neural Architecture Search**, **spiking/neuromorphic computing**, **federated
learning** (hype vs. deployed reality), **quantum machine learning**, **blockchain-for-X**,
**Semantic Web / OWL**, **expert systems / Fifth Generation Computer Systems**.
Out-of-domain controls: **high-Tc superconductors**, **memristor computing**,
**GaAs as a silicon replacement**, **hydrogen fuel cells for passenger cars**.

Target composition: **~15–20 failures against 5–10 successes**, so the suite tests both
error directions rather than only "did we catch the winner".

Prefer external label sources over hand-curation where possible: USPTO **PatentsView**
bulk data (free), NBER patent data, and historical Gartner Hype Cycle archives as a weak
label source for "peaked, then died".

---

## 5. Revised roadmap

**Decision (2026-07-30, owner):** ship an MVP on the **existing 2022–2026 corpus**. No
historical arXiv backfill for now.

Rationale, and a correction to the reviewer's initial framing: the pre-2022 backfill buys
exactly one thing — the ability to claim "it would have caught Transformers." That is a
credibility artifact, not an engineering dependency. **Layer A is already validatable on
the existing corpus** via a strict temporal split (train on origins ≤ 2024-06, test on
2024-07 → 2025-01, outcomes resolved by 2026-07), with thousands of labels and free
negatives. That *is* a real backtest — of research-attention durability rather than
commercialisation.

There is also a sequencing argument against backfilling now: extracting ~500K historical
papers with an extractor measured at **1.4 mentions per concept** (§2.1) would spend days
of compute scaling up a component already known to be broken. Fix extraction first, then
decide whether history is worth buying.

**Phase 1 — MVP (existing data only):** Track 0 → Track 6 → Track 2 → Track 5 fixes.
**Phase 2 — deferred:** Track 1 backfill, Track 3, Track 4, Layer B scorecard.

**Binding constraint on the MVP:** it ships labelled as **research-attention durability**,
never as commercialisation. The commercialisation claim requires Layer B, and Layer B
requires evidence that will not exist for some time. Mislabelling it reintroduces exactly
the unfalsifiability this redesign exists to remove.

### Track 0 — Data integrity repair *(BLOCKING — nothing is measurable until this lands)*

- [x] **Rebuild CO_OCCURS_WITH set-based in SQL — do NOT re-run `build_cooccurrence.py`.**
      AGE stores labels as ordinary Postgres tables (`research_graph."MENTIONS"`,
      `"Concept"`, `"Paper"`), so co-occurrence is a self-join on `start_id`, not 192,328
      per-paper cypher round trips. **Shipped as `app/graph/concept_materializer.py`**, in
      two stages against two new tables (migration `978492d12796`):
      `materialize_mentions()` lifted **2,175,578** `concept_mentions` rows out of
      2,483,568 raw AGE edges in **44.3 s**; `rebuild_cooccurrence(min_mentions=10)`
      produced **713,680** weighted edges in **7.1 s**. Total **51 s**, against ~28 h for
      the old script covering 43% of the corpus. Both stages are DELETE-then-INSERT, so
      re-running is idempotent — the defect that inflated edges across runs cannot recur.
      Weights derive **fresh from MENTIONS** rather than from edge multiplicity (which
      encoded re-run count, not co-occurrence). Supersedes the "increment on MERGE" idea.
- [x] **Drop `keyword_counts` as the velocity source entirely.** `VelocityTracker` now
      reads `concept_mentions` joined to `published_at` and buckets at arbitrary
      resolution (`week` default, `month` supported).
- [x] **Clean orphan graph nodes** — handled implicitly: `materialize_mentions` inner-joins
      `papers`, so orphan `Paper` nodes never reach `concept_mentions`.
- [x] **Fix partial-period truncation in velocity** — `is_partial_period` drops the
      incomplete trailing bucket. Confirmed on live data: the corpus ends 2026-07-20 and
      the stub week is now excluded.
- [x] **Zero-fill missing periods** — `zero_fill` densifies the series from a concept's
      first mention to the last complete bucket.
- [x] **Relabel monthly as monthly** — bucket is now explicit and configurable. The
      `weeks_of_data` **column name is retained** (renaming it needs a migration for no
      behavioural gain) but the default bucket really is weekly, so it is no longer a lie.
- [x] **Fix token matching** — concepts join on `concept_key`, the normalised exact key.
      The `ANY(:tokens)` match is gone.
- [x] **Purge stale `velocity_scores` rows** — each run replaces the table wholesale.
      `bridge_node_scores` still upserts; carried to the `graph_analyzer` item below.
- [x] **Concept deduplication via pgvector** — shipped as `app/graph/concept_deduplicator.py`
      plus migration `b1c4e77a9f30` (`concept_embeddings`, `concept_aliases`). Embeds
      **concept names**, not papers: ~18,650 names above the 10-mention floor versus
      337,325 papers of which only 1.5% are embedded. Neighbour search is a LATERAL k-NN
      probe against an ivfflat index — a plain threshold self-join would have computed
      ~174M pairs and ignored the index entirely. Clusters are connected components
      (union-find), canonical = most-mentioned, ties broken lexicographically so the
      result never depends on input order. **Merges are recorded in `concept_aliases`
      with their scores rather than applied destructively to `concept_mentions`**, so the
      threshold stays auditable and reversible. The 0.94 threshold is a starting point,
      not a measured constant — it must be validated against the audit query.
- [x] **Replace min-max-over-current-set normalisation** in `app/graph/graph_analyzer.py`.
      Found **four** duplicated sites, not three (`analyze`, `read_signals`,
      `read_signals_page`, `read_signals_for_date_range`) — each carrying its own copy of
      the 0.6/0.4 weights. Collapsed into one `_build_signals` helper using
      `fit_normalizer`/`apply_normalizer`; 291 → 246 lines. The stats are still fitted on
      the data being scored, which is correct for ranking one run but not for comparing
      runs; the explicit fit/apply split is what makes Layer A's persisted training-window
      constants a substitution rather than a rewrite.
- [x] **Purge stale `bridge_node_scores`** — now a full replace, matching `velocity_scores`.
- [x] **Correct `CLAUDE.md` §14** — dataset line, graph counts, and the analysis results
      (which are artifacts of the pre-Track-0 pipeline and are now labelled as such).
      Added §17 recording the new tables, the scripts, and the traps.
- [x] **Wire the materializer into the pipeline** — `scripts/rebuild_concept_graph.py`,
      with `--min-mentions`, `--skip-mentions`, and `--dedup`. `build_cooccurrence.py` is
      marked DEPRECATED — do not run.
- [x] **Fix the trend dead-band** — an absolute `1e-9` epsilon on a noisy second
      derivative made "stable" unreachable (196/264 "decelerating", exactly 1 "stable").
      `_classify` now compares the velocity's drift across the window against the
      velocity's own scale, floored by the mean absolute first difference so concepts
      with near-zero net velocity are not judged against ~0.
- **Done when:** the graph covers the full corpus, edge weights are true co-occurrence
  counts, and "Large Language Models" is no longer labelled decelerating.
  **Status: substantially met.** The graph now spans 2022–2026 (2025: 113,517 papers and
  2026: 77,273 were previously absent entirely). "Large Language Models" is no longer a
  truncation artifact at −3,526/week; it reads −0.84 papers/week, which is a real
  measurement of a saturating umbrella term rather than a bug.

### Track 1 — Historical backtest foundation *(DEFERRED to Phase 2)*

**Corpus question: decided — no backfill for the MVP.** Layer A's temporal split supplies
validation without it (see §5 preamble). Revisit only after Track 6 shows extraction
quality is good enough to be worth extending backwards. CRISPR / mRNA / Li-ion are
unreachable on this corpus at any cost and are struck from the case list permanently.

When Phase 2 begins, prefer the **cheap variant first**: metadata + TF-IDF `KeywordIndexer`
backfill to ~2012 with **no LLM extraction** (~1–2 h of arXiv API time via the existing
`backfill_historical.py`). That alone makes Transformers (2017) and CNNs (2012) testable
on keyword trajectories, and extends Layer A's validation window from 4.5 to ~14 years —
without paying for 500K LLM extractions.
- [ ] Build "time machine" mode: re-run analysis using only papers published before a
      cutoff. Must enforce **no leakage** — normalisation, dedup clusters and vocabulary
      all derived from pre-cutoff data only.
- [ ] Assemble the falsification suite: **15–20 failures + 5–10 successes** (§4).
- [ ] Scoring rubric: rank of the concept before inflection, lead time in quarters, and
      — equally weighted — **false-positive rate on the failure set**.
- [ ] Version results in `store/backtest_results/`.
- **Done when:** a runnable script takes a cutoff + concept and reports rank and lead
  time, with a baseline report covering both successes and failures.

### Track 2 — Layer A model *(this is where fitting is legitimate)*

- [ ] Construct (concept, origin-month) instances with H = 18/24 month outcomes.
- [ ] Fit a discrete-time hazard model; evaluate on a strict temporal split.
- [ ] Compare against the three mandatory baselines (§4). Report the comparison even if
      the graph features lose — especially then.
- [ ] Report calibration honestly (reliability curve, Brier score).
- **Done when:** a validated durability probability exists per concept, and the baseline
  comparison is published in `store/backtest_results/`.

### Track 3 — Temporal trajectories *(feeds Track 2)*

- [ ] Quarterly graph snapshots; per-concept centrality/mention time series.
- [ ] Trajectory-shape features: slope, curvature, Bass inflection estimate **plus its
      standard error** (§4 — instability is itself the signal).
- **Done when:** trajectories are queryable and available as Track 2 features.

### Track 4 — External signals *(priority order inverted from the original plan)*

The original ordering assumed affiliation data was free. It is not (§2.5).

- [ ] **Patents first.** USPTO PatentsView / Google Patents BigQuery public data — bulk
      download, free, no per-request rate limit, decades of history. Measure
      paper→patent lag per concept. **Cheaper and deeper coverage than affiliation.**
- [ ] **Affiliation second, and gated on a coverage probe.** Sample ~1,000 papers via
      Semantic Scholar with `authors.affiliations` requested; **measure actual population
      rate before committing** to a ~28 h (API key) / ~281 h (anonymous) backfill.
      Requires: a migration adding an affiliation column, a `_FIELDS` change, and a
      `_parse_response` change. Abandon if coverage is too sparse to be a signal.
- [ ] GitHub adoption via GH Archive on BigQuery — stretch, unchanged.
- **Done when:** patent lag is computed per concept; affiliation is either computed or
  explicitly abandoned with the measured coverage rate recorded here.

### Track 5 — Layer B scorecard, and demote the LLM

- [ ] Build the unfitted scorecard (§4), weights documented with literature citations.
- [ ] Run the falsification suite; **publish failures**, do not tune weights to pass it.
- [ ] **Fix `prediction_synthesizer.py:55`** (`"time_horizon_months": 12` literal) — a
      live bug, ship it independently of this track.
- [ ] **Add a join key**: constrain `emerging_directions[].direction` to a concept in the
      input signal set, so predictions are attributable and scoreable (§2.4).
- [ ] Fix the "past 30 days" prompt text to match the actual window.
- [ ] Make `_FALLBACK_REPORT` a factory, not a shared instance.
- [ ] Restrict the LLM to narrating computed numbers with citations. **The LLM does not
      get to invent the number.**
- **Done when:** reports carry a computed Layer A probability and a Layer B index with
  stated uncertainty, and every claim traces to a signal.

### Track 6 — Concept extraction quality *(new)*

Everything downstream inherits extraction quality, and it has never been measured.

- [ ] Hand-label a gold set (~200 papers) for concept precision/recall.
- [ ] Measure the current Ollama extractor against it; compare backends.
- [ ] Publish the numbers. A pipeline built on unmeasured extraction is unfalsifiable at
      the source, no matter how good the modelling above it is.

---

## 6. Explicit non-goals

- Not replacing ARIS/simulation — separate, already-built layer.
- Not chasing paid data (Crunchbase/PitchBook) until free sources are exhausted.
- Not deep learning for the prediction model — explainable first; escalate only on
  demonstrated failure against the Track 1 suite.
- **Not fitting a commercialisation classifier on hand-picked historical cases.** See §3.
- Not presenting Layer A durability as if it were commercialisation. The two layers
  ship with different labels and different stated confidence, permanently.

---

## 7. Progress log

- **2026-07-30** — Plan created (first pass, Sonnet 5). Five tracks proposed. No tracks started.
- **2026-07-30** — **Second independent review (Opus 5). Plan substantially revised.**
  All §2 claims re-verified against code *and* the live database. Outcome:
  - **Confirmed:** unweighted co-occurrence, two-point velocity, ANY-not-ALL token
    matching, hardcoded 0.6/0.4, uncalibrated LLM confidence, `time_horizon_months: 12`
    literal at line 55, no external signals.
  - **Corrected:** (a) the DiGraph→Graph change is a memory win, not an accuracy fix —
    reciprocal edges already exist; (b) `_classify_trend` measures consecutive growth,
    not acceleration; (c) **Track 4's "the data already exists" premise is false** —
    `paper_authors` has **0 rows**, has no affiliation column, and the S2 client never
    requests one; (d) **Track 1 was not executable** — the corpus starts 2022, so
    Transformers/CNNs need a historical backfill and CRISPR/mRNA/Li-ion are outside the
    ingested categories entirely.
  - **New (missed by the first pass):** the co-occurrence graph **contains no paper
    after 2024-12-31** (192,328 papers unprocessed); the velocity signal is a
    **partial-month truncation artifact** ("Large Language Models" stored as
    `velocity = −3,526, decelerating`); `keyword_counts` is **monthly, not weekly**;
    ~24% **duplicate parallel edges** with multiplicity tracking re-run count;
    betweenness at **k=200 over 1.2M nodes** is statistically void and semantically
    measures genericness; stale score rows pollute normalisation; min-max normalisation
    **leaks in backtests**; predictions have **no join key** to concepts.
  - **Design change:** split into **Layer A** (research-attention durability — fitted,
    validated, thousands of in-corpus labels, negatives free) and **Layer B**
    (commercial propensity — unfitted scorecard + falsification suite). Adopted
    **discrete-time survival/hazard** as the primary framing; Bass/S-curve **as a feature
    only** (not identifiable pre-inflection); link prediction **scoped to replacing
    invented convergences**. Added **Track 0 (data integrity, blocking)** and **Track 6
    (extraction quality)**; inverted Track 4 priority to **patents before affiliation**.
  - No implementation started — review pass only.
- **2026-07-30** — **Scope decided by owner: MVP on existing data, no historical backfill.**
  Owner's challenge — *"I do not understand why do we need to get the data from 2012. Can
  not we just use the existing data and finish the MVP?"* — was accepted as correct; the
  reviewer's initial framing over-weighted the historical backtest. Consequences recorded
  in §5: Track 1 deferred to Phase 2 (with the cheap metadata-only variant preferred when
  it resumes); Phase 1 MVP = Track 0 → Track 6 → Track 2 → Track 5 fixes. Binding
  constraint added: the MVP ships labelled **research-attention durability**, not
  commercialisation.
  - **Track 0 re-scoped after measurement.** The ~37 h co-occurrence backfill was wrong:
    AGE label tables are ordinary Postgres tables, so the full-corpus weighted graph is a
    **single SQL self-join — 8,435,948 ordered pairs, minutes not hours** — which closes
    the 2025–26 gap, removes the ~24% duplicate edges, and produces true weights at once.
    Velocity moves off `keyword_counts` to `MENTIONS ⋈ papers.published_at`, giving
    arbitrary time resolution and killing the ANY-token bug.
  - **Track 6 promoted to run alongside Track 0.** Measured **1.4 mentions per concept**
    (1,206,519 concepts / 1,687,985 mentions) means the vocabulary is almost entirely
    singletons — an extraction-quality problem, not a deduplication problem. Filter to
    concepts with ≥10 mentions before embedding anything.

- **2026-07-30 (later)** — **Track 0 implemented.** Built TDD; 465 tests pass (four
  pre-existing Airflow-import collection errors are unrelated and predate this work).
  - **New modules.** `app/analytics/concept_series.py` (pure time-series maths, no I/O,
    41 unit tests), `app/graph/concept_materializer.py` (12 integration tests), two ORM
    models, migration `978492d12796`. `app/analytics/velocity_tracker.py` rewritten onto
    `concept_mentions` (17 integration tests). `tests/unit/test_velocity_tracker.py`
    **deleted**: it mocked the session, so it could only assert that the arithmetic
    matched itself, and every real defect lived in the SQL/maths interaction it could not
    reach. Its replacement runs on real Postgres.
  - **Live results.** 2,175,578 mentions and 713,680 weighted edges rebuilt in **51 s**.
    The 19-month blind spot is closed.
  - **Alembic hazard recorded.** `--autogenerate` emitted `op.drop_table('paper_embeddings')`
    because that table is managed by raw SQL and has no model to diff against. Removed by
    hand; the migration docstring carries the warning. Live embedding rows verified intact.
  - **[NEW] The velocity estimator was mathematically degenerate — found only by running
    it on real data.** `mean(diffs(x))` telescopes to `(x[-1] − x[0])/(n−1)`: it looks
    like an average but consults **only the two endpoints**. Over 238 weekly buckets this
    returned a near-zero, faintly negative slope for *every* concept in the corpus. The
    smoothing window disguised it; the unit tests did not catch it because they used
    linear series, for which the two estimators agree exactly. Replaced with a
    **least-squares slope**, plus a **52-week lookback** — momentum is a recent property,
    and a slope fitted across the whole corpus answers "how did this do since 2022", not
    "is it rising now". Six tests added that fail under endpoint arithmetic.
  - **Signal now validated as discriminating.** Across 264 concepts with ≥300 mentions:
    67 rising / 130 falling. Rising: `llm agents`, `vision language action models`,
    `flow matching`, `world models`, `speculative decoding`, `lora`, `autonomous agents`.
    Falling: `large language models`, `deep learning`, `artificial intelligence`,
    `machine learning`, `natural language processing`. Specific techniques displacing
    saturated umbrella terms is the expected 2025–26 pattern, and is the first output of
    this system that survives inspection.
  - **[NEW] Extraction placeholders quantified — hard evidence for Track 6.**
    `method one` appears in **10,564 papers**, making it the single most-extracted
    "concept" in the corpus; `concept one` 770, `concept two` 715, `method two` 43. The
    extractor is copying literal example values out of its own prompt schema — the same
    failure mode as the hardcoded `"time_horizon_months": 12` in the prediction prompt.
    Its velocity is exactly 0.00, so it is inert noise rather than a false signal, but it
    pollutes the co-occurrence graph: the highest-weighted edge overall was
    `concept one ↔ concept two` at 603.
  - **[NEW] The `trend` label is near-useless as currently thresholded.** 196 of 264
    concepts are labelled "decelerating" and exactly **1** is "stable", because the
    dead-band is `1e-9` — an absolute epsilon applied to a noisy real-valued second
    derivative. `velocity` is sound; `trend` needs a scale-relative dead-band before any
    report or UI consumes it. **Fixed below.**

- **2026-07-31** — **Track 0 completed.** 486 tests pass.
  - **Trend dead-band made scale-relative.** `_classify` compares the velocity's drift
    across the estimation window (`acceleration × periods`) against the velocity's own
    scale, floored by the mean absolute first difference so concepts with near-zero net
    velocity are not judged against ~0. Tolerance is a parameter (default 0.25).
  - **`graph_analyzer.py` de-duplicated.** Four copies of the min-max arithmetic and the
    0.6/0.4 weights — not three — collapsed into `_build_signals` on
    `fit_normalizer`/`apply_normalizer`. 291 → 246 lines. `bridge_node_scores` joins
    `velocity_scores` in being fully replaced per run.
  - **Concept deduplication shipped and audited.** 18,650 concept names embedded in
    502 s; `concept_aliases` rebuilt in 32 s.
  - **[NEW] Embedding similarity alone is not a safe dedup signal — the audit caught it.**
    At cosine 0.94 the first run produced 2,094 aliases including
    `semi automated pipeline → automated pipeline` (opposite meaning),
    `evolutionary multi objective optimization → multi objective optimization` (a
    distinct subfield), `conditional generative models → conditional generative
    adversarial networks` (superset into subset), and `retinal fundus images → fundus
    images`. These score *high* precisely because they share nearly every token: the one
    differing word carries the entire meaning. Raising the threshold does not fix this
    — it is a property of the signal, not the cutoff.
  - **Resolution: embeddings propose, lexical rules confirm.** `is_lexical_variant`
    accepts a merge only when the names differ by word order, pluralisation, or an
    acronym of the other name. Function words are excluded from acronym matching after
    `on` matched "reinf-**o**-rceme-**n**-t" and merged `reinforcement learning
    policies` into `on policy reinforcement learning`. Result: **2,094 → 1,291 aliases,
    ~800 false merges removed**, and every merge at the threshold boundary is now a
    genuine variant. The guard is deliberately conservative — it loses real merges such
    as `long tail`/`long tailed` rather than silently fusing distinct concepts.
  - **Merges are recorded, not applied.** `concept_aliases` stores `alias → canonical`
    with the score; `concept_mentions` is untouched. The threshold stays auditable and
    reversible, and 28 chained merges (no direct pair) are findable via `similarity = 0`.
  - **Remaining known defect:** `method one` (10,564 papers) and the other extraction
    placeholders are still in `concept_mentions`. Track 6.
