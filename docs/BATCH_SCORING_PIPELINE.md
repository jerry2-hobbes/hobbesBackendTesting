# Batch Custom Eval Scoring Pipeline

A pipeline to score real production Langfuse traces against org-specific custom eval criteria, post results back to Langfuse, and log runs in the database.

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Database Schema](#database-schema)
4. [API Endpoints](#api-endpoints)
5. [Pipeline Steps](#pipeline-steps)
6. [Trigger Types](#trigger-types)
7. [Concurrency Guard](#concurrency-guard)
8. [Score Deduplication](#score-deduplication)
9. [Integration Points](#integration-points)
10. [Testing](#testing)
11. [Key Files](#key-files)

---

## Overview

The batch scoring pipeline enables automated scoring of production Langfuse traces against an organization's custom evaluator criteria. It can be triggered:

- **On demand** via the REST API
- **On version publish** when a new eval set version is activated
- **As optimizer preflight** before the prompt optimization pipeline runs

Scores are posted to Langfuse using idempotent `score_id` keys and logged in PostgreSQL for audit/tracking.

---

## Architecture

```
┌──────────────────┐      POST /trigger
│  API Router      │◄─────────────────────
│  (batch_scoring_ │
│   router.py)     │
└────────┬─────────┘
         │ BackgroundTasks
         ▼
┌──────────────────┐
│  BatchScoring    │
│  Service         │
│  (batch_scoring_ │
│   service.py)    │
├──────────────────┤
│ 1. Concurrency   │     ┌──────────────┐
│    guard         │     │ PostgreSQL   │
│ 2. Resolve       │◄───►│ (schedules / │
│    versions      │     │  runs)       │
│ 3. Create run    │     └──────────────┘
│ 4. Fetch traces  │     ┌──────────────┐
│ 5. Filter scored │◄───►│ Langfuse     │
│ 6. Score traces  │     │ (traces /    │
│ 7. Post scores   │     │  scores)     │
│ 8. Finalize      │     └──────────────┘
└──────────────────┘
         ▲
         │ Lazy imports
         ▼
┌──────────────────┐     ┌──────────────┐
│ CustomEvalService│     │ TraceFetcher  │
│ (scoring engine) │     │ (Langfuse SDK)│
└──────────────────┘     └──────────────┘
```

---

## Database Schema

### `custom_eval_scoring_schedules`

One row per organization — acts as a CDC (change data capture) record.

| Column | Type | Description |
|---|---|---|
| `id` | UUID (PK) | Auto-generated |
| `organization_id` | TEXT (FK, unique) | Org identifier |
| `is_enabled` | BOOLEAN | Whether scheduled scoring is active |
| `cron_expressions` | JSONB | Cron schedule(s) for automated runs |
| `active_eval_set_versions` | JSONB | Snapshot of active version IDs at last run |
| `first_run_at` | TIMESTAMPTZ | When the first run ever completed |
| `last_run_at` | TIMESTAMPTZ | When the most recent run completed |
| `last_run_status` | TEXT | Status of last run |
| `created_by_user_id` | TEXT | User who created the schedule |
| `updated_by_user_id` | TEXT | User who last modified |

### `custom_eval_scoring_runs`

One row per pipeline execution.

| Column | Type | Description |
|---|---|---|
| `id` | UUID (PK) | Auto-generated |
| `organization_id` | TEXT (FK) | Org identifier |
| `schedule_id` | UUID (FK) | Link to scoring schedule |
| `trigger_type` | TEXT | `on_demand`, `optimizer_preflight`, `scheduled` |
| `status` | TEXT | `pending`, `running`, `completed`, `failed` |
| `active_versions_used` | JSONB | Version snapshot for this run |
| `select_criteria_keys` | JSONB | Optional list of criteria keys to score (null = all) |
| `trace_window_start` | TIMESTAMPTZ | Date range start |
| `trace_window_end` | TIMESTAMPTZ | Date range end |
| `traces_fetched` | INTEGER | Total traces retrieved from Langfuse |
| `traces_already_scored` | INTEGER | Traces skipped (already fully scored) |
| `traces_scored` | INTEGER | Traces successfully scored |
| `traces_failed` | INTEGER | Traces that failed scoring |
| `scores_posted` | INTEGER | Individual score values posted to Langfuse |
| `error_message` | TEXT | Error details if failed |
| `metadata` | JSONB | Extra data (e.g. `failed_trace_ids`) |
| `started_at` | TIMESTAMPTZ | Pipeline start time |
| `completed_at` | TIMESTAMPTZ | Pipeline end time |

### Migration

Located at: `supabase/migrations/20260304000000_create_custom_eval_scoring_tables.sql`

Includes:
- Table creation with indexes
- `updated_at` triggers
- RLS policies (CRUD operations scoped by org)

---

## API Endpoints

Base path: `/api/evals/custom-eval-scoring`

### POST `/{org_id}/trigger`

Trigger on-demand batch scoring. Returns immediately; scoring runs in the background.

**Request body:**
```json
{
  "select_criteria_keys": ["greeting_quality", "objection_handling"],
  "trace_ids": null,
  "max_traces": 200
}
```

**Response (200):**
```json
{
  "run_id": "uuid",
  "organization_id": "org-id",
  "status": "pending",
  "message": "Batch scoring triggered. Poll the run endpoint for progress."
}
```

**409 Conflict:** Returned if a run is already in progress.

### GET `/{org_id}/schedule`

Get the scoring schedule / CDC config for an org.

**404:** No schedule found.

### PUT `/{org_id}/schedule`

Create or update the scoring schedule. Auto-creates if missing.

```json
{
  "is_enabled": true,
  "cron_expressions": ["0 */6 * * *"]
}
```

### GET `/{org_id}/runs?page=1&limit=20`

List scoring run logs (paginated, newest first).

### GET `/{org_id}/runs/{run_id}`

Get a single scoring run detail.

---

## Pipeline Steps

### Step 1: Concurrency Guard

- Checks for existing `running` runs for the org
- Recent runs (< 30 minutes) → reject with `ConcurrencyConflictError`
- Stale runs (≥ 30 minutes) → mark as `failed` and proceed

### Step 2: Resolve Active Versions

- Calls `CustomEvalService.list_active_versions_for_org()`
- Applies optional `select_criteria_keys` filter to narrow criteria
- Creates a version snapshot for the run

### Step 3: Create Run Log

- Creates `CustomEvalScoringRun` record with `status="running"`
- Updates CDC schedule with `last_run_status="running"`

### Step 4: Fetch Traces

Date range logic depends on trigger type:

| Trigger | Date Range |
|---|---|
| Normal (with prior run) | `last_run_at` → now (capped at 7 days) |
| First run ever | now - 7 days → now |
| Explicit `trace_ids` | Fetch individual traces by ID (no date range) |

### Step 5: Filter Already-Scored Traces

- Builds the full set of expected `custom::<set_slug>::<criterion_key>` score names
- For each trace, checks if ALL expected scores already exist in Langfuse
- Parallel score checking with semaphore (concurrency limit = 10)
- Only passes through traces missing at least one expected score

### Step 6-7: Score and Post

- For each unscored trace:
  - Extracts output text (`transcript_text` or JSON dump)
  - Calls `CustomEvalService.evaluate_trace_with_active_evaluators()`
  - Posts each score to Langfuse with idempotent `score_id="{trace_id}:{score_name}"`
  - Flushes Langfuse after each trace
- Per-trace error isolation: one failed trace doesn't stop others

### Step 8: Finalize

- Updates run counters (`traces_scored`, `traces_failed`, `scores_posted`)
- Updates CDC schedule (`last_run_at`, `last_run_status`)
- Sets `first_run_at` if this is the org's first-ever run

---

## Trigger Types

| Type | Source | When |
|---|---|---|
| `on_demand` | REST API `POST /trigger` | Manual user trigger |
| `optimizer_preflight` | `pipeline.py` `_preflight_custom_eval_scoring()` | Before prompt optimization runs |
| `scheduled` | (future) Cron-based trigger | Automated periodic scoring |

---

## Concurrency Guard

- Only one scoring run per org at a time
- Runs older than 30 minutes are considered stale and terminated
- Both the API (quick pre-check) and service (full guard) enforce this
- `ConcurrencyConflictError` exception for programmatic callers

---

## Score Deduplication

Scores use idempotent `score_id` format:
```
{trace_id}:{score_name}
```

This means:
- Re-running the pipeline on the same traces produces the same score IDs
- Langfuse will update (not duplicate) existing scores
- The dedup check still filters at the service level for efficiency

---

## Integration Points

### Optimizer Preflight

Before the prompt optimization pipeline analyzes low-scoring traces, it checks if any traces are missing `custom::` scores. If so, it:

1. Triggers batch scoring for those specific traces
2. Re-fetches scores from Langfuse
3. Merges the new scores into the trace data

This ensures the feedback/correction agents have complete scoring data.

**File:** `backend/prompt_optimizer/pipeline.py` — `_preflight_custom_eval_scoring()`

---

## Testing

### Unit Tests

```bash
cd backend
pytest tests/evals/test_batch_scoring_service.py -v -s
```

**30 tests** covering:
- Output text extraction 
- Concurrency error types
- Score name building patterns
- Expected score name resolution
- Trace filtering (fully/partially scored)
- Score and post pipeline (success, error isolation, null handling)
- Pydantic schema validation
- ORM model instantiation
- Optimizer preflight (no-op, trigger, error graceful handling)

### Integration / E2E Tests

```bash
# Requires running server: docker compose up -d
# Requires EVALS_ALLOW_UNAUTH=true
cd backend
pytest tests/evals/test_batch_scoring_e2e.py -v -s
```

**13 tests** covering:
- Health check
- Schedule CRUD (create, read, update)
- Trigger batch scoring
- Run polling and completion
- Run listing and detail
- Concurrency conflict (409)
- 404 for non-existent resources
- Empty results for unknown orgs

---

## Key Files

| File | Purpose |
|---|---|
| `backend/evals/batch_scoring_service.py` | Core pipeline service (8-step scoring flow) |
| `backend/evals/batch_scoring_router.py` | REST API endpoints (5 routes) |
| `backend/evals/schemas.py` | Pydantic request/response schemas |
| `backend/db/models/eval_dataset.py` | ORM models (`CustomEvalScoringSchedule`, `CustomEvalScoringRun`) |
| `backend/evals/custom_eval_router.py` | Version publish rescore hook |
| `backend/prompt_optimizer/pipeline.py` | Optimizer preflight integration |
| `supabase/migrations/20260304000000_create_custom_eval_scoring_tables.sql` | DB migration |
| `backend/tests/evals/test_batch_scoring_service.py` | Unit tests (30 tests) |
| `backend/tests/evals/test_batch_scoring_e2e.py` | E2E integration tests (13 tests) |
