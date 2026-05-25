# Evaluation Batch → Prompt Optimizer Flow

This document describes the end-to-end flow for running multi-dataset evaluation simulations and optionally feeding results into the prompt optimization pipeline.

## Overview

The system allows users to:

1. **Create a batch** grouping multiple Langfuse datasets together.
2. **Run experiments** — execute the production prompt against every dataset item (transcript simulation + Langfuse evaluator scoring).
3. **Poll for scores** — wait for Langfuse-managed evaluators to score each trace.
4. **Trigger prompt optimization** — send the batch's low-scoring traces to the Feedback → Correction → Rewriter agents, then run a **staging-only** A/B test (production scores come from the batch, only the staging prompt is executed).

```
┌────────────────┐      ┌────────────────┐      ┌────────────────┐
│ POST /batches  │─────▶│ POST /{id}/run │─────▶│ POST /{id}/    │
│  (create)      │      │ (experiments)  │      │   scores       │
└────────────────┘      └────────────────┘      └───────┬────────┘
                                                        │
                                         scores done?   │
                                         ┌──────────────┘
                                         ▼
                                ┌────────────────┐
                                │ POST /{id}/    │
                                │   optimize     │
                                └────────────────┘
                                         │
                        ┌────────────────┬┴───────────────┐
                        ▼                ▼                ▼
                   Feedback        Correction        Rewriter
                    Agent            Agent            Agent
                        │                │                │
                        └────────┬───────┘                │
                                 ▼                        │
                          Upload staging ◀────────────────┘
                          prompt to Langfuse
                                 │
                                 ▼
                         Staging-only A/B test
                         (prod scores from batch)
```

---

## Database Tables

### `eval_simulation_batches`

Groups one or more evaluation runs into a logical batch.

| Column              | Type       | Description                                    |
|---------------------|------------|------------------------------------------------|
| `id`                | UUID (PK)  | Auto-generated                                 |
| `organization_id`   | UUID (FK)  | References `organizations.id`                  |
| `name`              | varchar    | User-defined batch name                        |
| `description`       | text       | Optional description                           |
| `prompt_name`       | varchar    | Langfuse prompt name used for the batch        |
| `dataset_names`     | jsonb      | Array of Langfuse dataset names                |
| `status`            | varchar    | `pending` → `running` → `scoring` → `completed` → `optimizing` → `optimization_complete` / `failed` |
| `aggregate_metrics` | jsonb      | Per-evaluator score averages after scoring      |
| `optimization_run_id` | UUID (FK)| Links to `prompt_optimization_runs.id` if optimized |
| `metadata`          | jsonb      | Arbitrary extra data                           |
| `created_by_user_id`| UUID (FK)  | User who created the batch                     |
| `created_at`        | timestamptz| Auto-set                                       |
| `updated_at`        | timestamptz| Auto-updated                                   |

### `eval_runs.batch_id`

New nullable FK column on `eval_runs` that references `eval_simulation_batches.id (ON DELETE SET NULL)`.

**Migration files:**
- `supabase/migrations/20260222020000_create_eval_simulation_batches.sql`

---

## API Endpoints

All endpoints live under **`/api/evals/batches`** (`evals/batch_router.py`).

### 1. Create Batch

```
POST /api/evals/batches
```

**Request body (`BatchCreateRequest`):**
```json
{
  "organization_id": "uuid",
  "name": "Q3 regression batch",
  "description": "optional",
  "prompt_name": "sales_agent_full_<org_id>",
  "dataset_names": ["dataset-a", "dataset-b"],
  "metadata": {}
}
```

**Response:** `BatchResponse` with generated `id` and status `pending`.

### 2. List Batches

```
GET /api/evals/batches?organization_id=<uuid>
```

Returns all batches for the org, newest first.

### 3. Get Batch (with runs)

```
GET /api/evals/batches/{batch_id}
```

Returns the batch plus all `eval_runs` and their `eval_run_items`.

### 4. Run Experiments

```
POST /api/evals/batches/{batch_id}/run
```

**Request body (`BatchRunRequest`):**
```json
{
  "prompt_label": "production",
  "max_concurrency": 3,
  "max_turns": 18,
  "metadata": {}
}
```

For each dataset in `dataset_names`:
1. Fetches the org prompt from Langfuse using `PromptService`.
2. Creates an `eval_run` row linked to the batch.
3. Runs the Langfuse experiment (transcript simulation).
4. Stores trace IDs in `eval_run_items`.

Updates batch status: `pending` → `running` → `scoring`.

### 5. Poll Scores

```
POST /api/evals/batches/{batch_id}/scores
```

**Request body (`BatchScoresRequest`):**
```json
{
  "timeout_seconds": 600,
  "poll_interval_seconds": 15,
  "min_evaluators_per_item": 3
}
```

Polls Langfuse for evaluator scores on every trace, persists them in `eval_run_items.scores`, and computes `aggregate_metrics` on the batch.

Score format in `eval_run_items.scores`:
```json
{
  "evaluator_name": {
    "score": 75.5,
    "reasoning": "The response was mostly good but..."
  }
}
```

Updates batch status → `completed` on success.

### 6. Trigger Optimization

```
POST /api/evals/batches/{batch_id}/optimize
```

**Request body (optional overrides):**
```json
{
  "score_threshold": 0.6,
  "min_failed_traces": 3,
  "max_changes": 5,
  "enable_ab_test": true
}
```

**What happens:**
1. Builds an `OptimizationConfig` with `source_eval_batch_id` set.
2. The pipeline's `run()` method detects this and calls `_load_traces_from_eval_batch()` instead of fetching traces from Langfuse.
3. Scores from `eval_run_items` are normalised from 0-100 → 0-1 for the feedback agent.
4. Full trace content is enriched from Langfuse for transcript context.
5. Feedback → Correction → Rewriter agents run normally.
6. Optimized prompt uploaded to Langfuse with `staging` label.
7. If A/B testing enabled, runs **staging-only** via `ABTestService.run_ab_test_staging_only()`:
   - Production scores loaded directly from the eval batch DB.
   - Only the staging prompt is executed against the same datasets.
   - Comparison and verdict computed normally.

Updates batch status → `optimizing` → `optimization_complete`.

---

## Pipeline Modifications

### `prompt_optimizer/pipeline.py`

**New method: `_load_traces_from_eval_batch(batch_id, prompt_name, score_threshold)`**

- Queries `eval_runs` and `eval_run_items` via asyncpg.
- Normalises scores from 0-100 to 0-1 scale.
- Identifies items with any evaluator scoring below `score_threshold`.
- Fetches full trace content from Langfuse API for each low-score item.
- Returns a `TraceFetchResult` compatible with the rest of the pipeline.

**Modified `run()` method:**
- At **Step 2**: If `config.source_eval_batch_id` is set, calls `_load_traces_from_eval_batch()` instead of `trace_fetcher.fetch_traces_with_scores()`.
- At **Step 9**: If `config.source_eval_batch_id` is set, calls `ab_test_service.run_ab_test_staging_only()` instead of `run_ab_test()`.

### `prompt_optimizer/services/ab_test_service.py`

**New methods:**

- `_load_production_scores_from_batch(batch_id)` — Queries eval batch scores from DB, aggregates per-evaluator stats (on 0-100 scale matching `_collect_scores()`).
- `run_ab_test_staging_only(...)` — Skips production experiment execution, uses pre-computed production scores from the eval batch, runs only staging experiments, then compares and tags.

### `prompt_optimizer/schemas/models.py`

- Added `source_eval_batch_id: Optional[str]` to `OptimizationConfig`.

---

## Eval Endpoint Prompt Loading Refactor

The main eval router's `/api/evals/experiments/run` endpoint was refactored to fetch org-specific prompts from Langfuse (matching the prompt optimizer's approach) instead of building prompts at runtime from configs.

**New flow:**
1. `PromptService.find_org_prompt_name(organization_id)` — finds the Langfuse prompt matching the org.
2. `PromptService.get_prompt_from_langfuse(name, label="production")` — fetches the full pre-built prompt text.
3. Falls back to legacy `build_prompt_for_agent()` if no Langfuse prompt is found.

---

## Score Scale Reference

| Context                          | Scale  | Notes                              |
|----------------------------------|--------|------------------------------------|
| `eval_run_items.scores`          | 0-100  | Raw Langfuse evaluator output      |
| Pipeline `TraceFetchResult`      | 0-1    | Normalised for feedback agent      |
| A/B test `_collect_scores()`     | 0-100  | Raw scale for comparison           |
| `OptimizationConfig.score_threshold` | 0-1 | Applied after normalisation        |

---

## File Map

| File | Change |
|------|--------|
| `supabase/migrations/20260222020000_create_eval_simulation_batches.sql` | New table + `eval_runs.batch_id` FK column |
| `backend/db/models/eval_dataset.py` | `EvalSimulationBatch` model + `batch_id` on `EvalRun` |
| `backend/evals/schemas.py` | Batch request/response schemas |
| `backend/evals/batch_router.py` | New router with 6 endpoints |
| `backend/evals/router.py` | Refactored prompt loading |
| `backend/prompt_optimizer/schemas/models.py` | `source_eval_batch_id` field |
| `backend/prompt_optimizer/pipeline.py` | `_load_traces_from_eval_batch()` + branching |
| `backend/prompt_optimizer/services/ab_test_service.py` | `run_ab_test_staging_only()` |
| `backend/main.py` | Wire `eval_batch_router` |
