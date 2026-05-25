# Prompt Optimization Runs Table Documentation

This document describes the `prompt_optimization_runs` table schema, column details, and how values are populated by the prompt optimizer pipeline.

> **See also:** [PROMPT_OPTIMIZER_E2E_GUIDE.md](PROMPT_OPTIMIZER_E2E_GUIDE.md) for a full guide on running the pipeline end-to-end, including A/B testing, configuration, and troubleshooting.

## Table Overview

**Table Name:** `prompt_optimization_runs`

**Purpose:** Tracks prompt optimization pipeline runs per organization, storing processed traces, identified patterns, proposed changes, and prompt versions.

**Database:** Supabase PostgreSQL

---

## Key Implementation Details

### Organization ID to Company Name Mapping

The fallback filtering uses company name when `organization_id` is not present in trace metadata:

1. **Primary lookup**: `TrackingService.get_organization_name(organization_id)` queries:
   ```sql
   SELECT name FROM organizations WHERE id = '{organization_id}' LIMIT 1
   ```
2. **Returns**: Organization name, lowercased and stripped
3. **Used in**: `trace_fetcher.py` as fallback filter when trace metadata lacks `organization_id`
4. **Matching**: Case-insensitive comparison of `trace.metadata.company_name` against the organization name

### Prompt Name Construction

The `prompt_name` column stores the Langfuse prompt identifier:

1. **Primary method**: `PromptService.find_org_prompt_name()` searches Langfuse for any prompt containing the org_id pattern
2. **Fallback method**: `PromptService.get_org_prompt_name()` generates: `sales_agent_full_{company_slug}_org_{org_id_underscored}`
3. **Company slug**: Derived from `organizations.name` (lowercased, non-alphanumeric → underscores)
4. **Notes**: 
   - The "demo" part in some prompt names is NOT from DB - it's whatever was used when the prompt was originally created
   - The system finds the actual prompt name dynamically from Langfuse, not from DB columns

### Trace Counts and Uniqueness

| Field | Unique? | Description |
|-------|---------|-------------|
| `low_score_count` | **Yes** | Count of unique traces where **at least 1** evaluator score is below threshold. A trace is counted once regardless of how many evaluators fail on it. |
| `trace_ids_processed` | **Yes** | Array of unique trace IDs. No duplicates - one entry per trace that had low scores. |
| `trace_count` | **Yes** | Total unique traces fetched from Langfuse (before score filtering) |

### Failure Pattern Fields

**`evaluators_affected`** (in `failure_patterns`):
- **LLM-generated**: The Gemini Feedback Agent infers which evaluators are semantically related to each failure pattern based on the trace summaries it analyzed.
- It looks at which evaluator names appear in the low-scoring entries for the traces grouped under each pattern.
- Not a strict count — it's the agent's interpretation of which evaluators are most relevant to each pattern.

**`severity`**: LLM-generated classification (`high`/`medium`/`low`) based on the agent's assessment of impact and frequency of the pattern.

**Note**: The `frequency` field was removed. Trace count per pattern is not tracked; only the pattern description and severity matter.

### Changes Proposed Fields

**`priority`** (in `changes_proposed`): LLM-generated priority from 1 (highest) to 5 (lowest), indicating how urgently the Correction Agent thinks each change should be applied.

**Note**: The `confidence` field was removed from `changes_proposed` as it was LLM-generated with no calibrated meaning.

### `run_completed_at` Population

`run_completed_at` is set in two places:
1. **`TrackingService.update_run_status()`**: When status is set to `completed` or `failed` — this covers early exits (insufficient traces, no patterns, no changes) and error cases.
2. **`TrackingService.update_run_prompt()`**: When the new prompt is uploaded to Langfuse and status is set to `review` — this is the normal success path.

This means `run_completed_at` is always populated at the end of a run, regardless of how the run ends (success, early exit, or failure).

### Config Fields: `min_failed_traces` and `max_change_scope_percent`

**`min_failed_traces`** (default: 10):
- Minimum number of low-score traces required to trigger the AI optimization agents.
- If `low_score_count < min_failed_traces`, the pipeline exits early with status `completed` and a warning: "Insufficient low-score traces".
- Prevents wasting LLM calls when there isn't enough data to draw meaningful conclusions.

**`max_change_scope_percent`** (default: 20.0):
- Maximum percentage of the prompt that can be modified in a single run.
- Passed directly to the Correction Agent's LLM prompt as a constraint: "Maximum X% of the prompt can be modified".
- This is a **soft constraint enforced by the LLM**, not a hard code limit. The LLM is instructed to stay within this scope when proposing changes.
- Prevents large-scale rewrites that could destabilize a working prompt.

### Trace Fetching Order

Traces are fetched from Langfuse API with date filters:
- **Parameters**: `fromTimestamp` (start date), `toTimestamp` (end date)
- **Order**: Langfuse API returns traces **oldest first** within the date range
- **Pagination**: 100 traces per page, up to 100 pages (10,000 traces max)
- **Processing**: First matching traces are processed first (oldest)

### prompt_diff Usage

The `prompt_diff` column is:
- **For human review only** - not used programmatically
- Stored for audit trail and debugging
- Contains a text summary of changes between original and new prompt versions

### Primary Key & Relations

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `id` | UUID | NOT NULL | `gen_random_uuid()` | Unique identifier for the optimization run |
| `organization_id` | UUID | NOT NULL | - | Foreign key to `organizations(id)`. Cascades on delete. |
| `created_by_user_id` | UUID | NULL | - | Foreign key to `users(id)`. User who triggered the run. Set to NULL on user delete. |

### Prompt Identification

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `prompt_name` | TEXT | NOT NULL | - | Langfuse prompt name being optimized. Format: `sales_agent_full_demo_org_{org_id_underscored}` |

### Run Timing

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `run_started_at` | TIMESTAMPTZ | NULL | `NOW()` | When the pipeline started execution |
| `run_completed_at` | TIMESTAMPTZ | NULL | - | When the pipeline finished. Set by `update_run_prompt()` on successful upload (status=`review`) and by `update_run_status()` on early exits or failures. Always populated at end of run. |
| `created_at` | TIMESTAMPTZ | NULL | `NOW()` | Row creation timestamp |
| `updated_at` | TIMESTAMPTZ | NULL | `NOW()` | Row last update timestamp (auto-updated by trigger) |

### Run Status

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `status` | TEXT | NOT NULL | `'pending'` | Current run status |
| `error_message` | TEXT | NULL | - | Error details if status is `failed` |

**Status Values:**
- `pending` - Run created but not started
- `running` - Pipeline actively processing
- `completed` - Successfully finished all stages
- `failed` - Pipeline encountered an error
- `review` - New prompt uploaded, awaiting human review
- `ab_testing` - A/B test in progress (comparing production vs staging)
- `ab_passed` - A/B test completed; staging prompt outperformed production
- `ab_failed` - A/B test completed; staging prompt did not outperform production

### Trace Processing

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `last_trace_date` | TIMESTAMPTZ | NULL | - | Timestamp of the most recent trace processed |
| `trace_count` | INTEGER | NULL | `0` | Total number of **unique** traces fetched from Langfuse |
| `low_score_count` | INTEGER | NULL | `0` | Number of **unique** traces with **at least 1** evaluator score below threshold. One trace counted once regardless of how many evaluators fail. |
| `trace_ids_processed` | JSONB | NULL | `'[]'` | Array of **unique** trace IDs (no duplicates) |

### Analysis Results

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `evaluators_analyzed` | JSONB | NULL | `'{}'` | Map of evaluator names to failure counts |
| `failure_patterns` | JSONB | NULL | `'[]'` | Array of failure patterns identified by Feedback Agent |

**`evaluators_analyzed` Example:**
```json
{
  "eval_product_knowledge": 5,
  "eval_personality_alignment": 3,
  "eval_cta_effectiveness": 2
}
```

**`failure_patterns` Schema:**
```json
[
  {
    "pattern_id": "P1",
    "pattern_name": "Incomplete Discovery Phase",
    "description": "Agent skips qualification questions",
    "evaluators_affected": ["eval_discovery", "eval_qualification"],
    "example_reasoning": ["User wasn't asked about their use case"],
    "severity": "high"
  }
]
```

**Notes on `failure_patterns` fields:**
- `evaluators_affected`: LLM-inferred — the Feedback Agent identifies which evaluators are semantically related to each pattern based on the trace data it analyzed.
- `severity`: LLM-generated classification (`high`/`medium`/`low`).
- `frequency` field was **removed** — per-pattern trace counts are not tracked.

### Changes Proposed

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `changes_proposed` | JSONB | NULL | `'[]'` | Array of prompt changes proposed by Correction Agent |
| `changes_summary` | TEXT | NULL | - | Human-readable summary of all proposed changes |

**`changes_proposed` Schema:**
```json
[
  {
    "change_id": "C1",
    "action": "modify",
    "section_name": "DISCOVERY",
    "line_start": 350,
    "original_text": "Ask 2-3 questions",
    "new_text": "You MUST ask 2-3 clarifying questions",
    "rationale": "Address pattern where agent skips discovery",
    "related_patterns": ["P1"],
    "priority": 1
  }
]
```

**Notes on `changes_proposed` fields:**
- `priority`: LLM-generated (1 = highest, 5 = lowest). The Correction Agent assigns priority based on the severity of the pattern being addressed.
- `confidence` field was **removed** as it was LLM-generated with no calibrated meaning.

### Prompt Versioning

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `original_prompt_version` | TEXT | NULL | - | Version number of prompt before optimization |
| `new_prompt_version` | TEXT | NULL | - | Version number of newly uploaded prompt |
| `prompt_diff` | TEXT | NULL | - | Human-readable diff/summary of changes |

### Configuration & Run Config

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `config` | JSONB | NULL | `'{}'` | Configuration used for the optimization run |

**`config` Fields:**

| Field | Default | Description |
|-------|---------|-------------|
| `score_threshold` | 0.6 | Score below which a trace is counted as low-scoring |
| `min_failed_traces` | 10 | Minimum low-score traces required to start optimization. If below this, pipeline exits early. |
| `max_traces` | 1000 | Max traces fetched from Langfuse per run |
| `max_changes` | 5 | Max prompt changes the Correction Agent can propose |
| `max_change_scope_percent` | 20.0 | Max percentage of prompt that can be modified. Passed as a soft constraint to the Correction Agent's LLM prompt. |
| `target_label` | `"staging"` | Langfuse label applied to the uploaded prompt version |

**`config` Example:**
```json
{
  "organization_id": "aaca0efd...",
  "score_threshold": 0.6,
  "min_failed_traces": 10,
  "max_traces": 500,
  "max_changes": 5,
  "max_change_scope_percent": 20.0,
  "target_label": "staging"
}
```

---

## Indexes

| Index Name | Column(s) | Purpose |
|------------|-----------|---------|
| `idx_prompt_opt_runs_org_id` | `organization_id` | Filter runs by organization |
| `idx_prompt_opt_runs_status` | `status` | Filter runs by status |
| `idx_prompt_opt_runs_created_at` | `created_at DESC` | List recent runs first |
| `idx_prompt_opt_runs_prompt_name` | `prompt_name` | Filter runs by prompt |

---

## Row Level Security (RLS)

RLS is enabled. Policies ensure:
- Organizations can only view/modify their own runs
- Service role has full access for backend operations

---

## Triggers

**`prompt_optimization_runs_updated_at`**
- Fires: `BEFORE UPDATE`
- Action: Sets `updated_at` to `NOW()` automatically

---

## How Values Are Populated

### Pipeline Stage → Database Updates

| Stage | Method | Columns Updated |
|-------|--------|-----------------|
| **1. Create Run** | `TrackingService.create_run()` | `id`, `organization_id`, `prompt_name`, `status='pending'`, `run_started_at`, `config` |
| **2. Start Run** | `TrackingService.update_run_status(RUNNING)` | `status='running'`, `run_started_at` |
| **3. Fetch Traces** | `TrackingService.update_run_traces()` | `trace_count`, `low_score_count`, `trace_ids_processed`, `last_trace_date`, `evaluators_analyzed` |
| **4. Feedback Agent** | `TrackingService.update_run_analysis()` | `failure_patterns` |
| **5. Correction Agent** | `TrackingService.update_run_analysis()` | `changes_proposed`, `changes_summary` |
| **6. Upload Prompt** | `TrackingService.update_run_prompt()` | `original_prompt_version`, `new_prompt_version`, `prompt_diff`, `status='review'`, **`run_completed_at`** |
| **7. Early Exit / Error** | `TrackingService.update_run_status()` | `status`, **`run_completed_at`**, `error_message` (if failed) |

---

## Data Sources

| Column | Source |
|--------|--------|
| `organization_id` | API request parameter |
| `prompt_name` | Computed: `sales_agent_full_demo_org_{org_id}` |
| `trace_count` | Langfuse API: total traces returned |
| `low_score_count` | Computed: traces where any score < threshold |
| `trace_ids_processed` | Langfuse API: trace.id for each trace |
| `last_trace_date` | Langfuse API: most recent trace timestamp |
| `evaluators_analyzed` | Computed: count failures per evaluator |
| `failure_patterns` | Gemini AI: Feedback Agent output |
| `changes_proposed` | Gemini AI: Correction Agent output |
| `changes_summary` | Gemini AI: Correction Agent output |
| `original_prompt_version` | Langfuse API: current prompt version |
| `new_prompt_version` | Langfuse API: uploaded prompt version |
| `prompt_diff` | Computed: diff between old/new prompt |

---

## Usage Examples

### Get Last Successful Run Date
```python
result = client.table("prompt_optimization_runs").select(
    "last_trace_date"
).eq(
    "organization_id", org_id
).eq(
    "status", "completed"
).order(
    "created_at", desc=True
).limit(1).execute()
```

### List Recent Runs for Organization
```python
result = client.table("prompt_optimization_runs").select(
    "id, prompt_name, status, trace_count, low_score_count, "
    "run_started_at, run_completed_at, changes_summary, new_prompt_version"
).eq(
    "organization_id", org_id
).order(
    "created_at", desc=True
).limit(10).execute()
```

### Get Failed Runs with Errors
```python
result = client.table("prompt_optimization_runs").select(
    "id, run_started_at, error_message"
).eq(
    "organization_id", org_id
).eq(
    "status", "failed"
).order(
    "created_at", desc=True
).execute()
```

---

## Migration

**Migration File:** `supabase/migrations/20260218000000_create_prompt_optimization_runs.sql`

To create the table manually:
```bash
cd backend
python -m prompt_optimizer.scripts.create_table
```

---

## Related Files

| File | Purpose |
|------|---------|
| [tracking_service.py](../backend/prompt_optimizer/services/tracking_service.py) | Database operations for run tracking |
| [pipeline.py](../backend/prompt_optimizer/pipeline.py) | Main optimization pipeline that creates/updates runs |
| [api_schemas.py](../backend/prompt_optimizer/api_schemas.py) | API request/response schemas |
| [router.py](../backend/prompt_optimizer/router.py) | FastAPI endpoints for prompt optimizer |
| [ab_test_tracking.py](../backend/prompt_optimizer/services/ab_test_tracking.py) | A/B test DB operations |
| [ab_test_service.py](../backend/prompt_optimizer/services/ab_test_service.py) | A/B test orchestrator |

---

## A/B Test Runs Table

**Table Name:** `prompt_ab_test_runs`

**Purpose:** Tracks A/B test comparisons between production and optimized (staging) prompts. Each row links to a `prompt_optimization_runs` row that triggered it.

**Migration File:** `supabase/migrations/20260220000000_create_prompt_ab_test_runs.sql`

### Column Reference

#### Primary Key & Relations

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `id` | UUID | NOT NULL | `gen_random_uuid()` | Unique identifier for the A/B test run |
| `optimization_run_id` | UUID | NOT NULL | — | FK to `prompt_optimization_runs(id)`. Cascades on delete. |
| `organization_id` | UUID | NOT NULL | — | FK to `organizations(id)`. Cascades on delete. |
| `prompt_name` | TEXT | NOT NULL | — | Langfuse prompt name being tested |

#### Prompt Versions

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `production_prompt_version` | TEXT | NULL | — | Langfuse version of the current production prompt |
| `staging_prompt_version` | TEXT | NULL | — | Langfuse version of the newly optimized prompt |

#### Datasets & Experiments

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `datasets_used` | JSONB | NULL | `'[]'` | Array of datasets used: `[{"dataset_name": "...", "item_count": 3}]` |
| `production_run_ids` | JSONB | NULL | `'[]'` | Production experiment runs: `[{"dataset_name": "...", "langfuse_run_name": "...", "trace_ids": [...]}]` |
| `staging_run_ids` | JSONB | NULL | `'[]'` | Staging experiment runs (same structure) |

#### Scores

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `production_scores` | JSONB | NULL | `'{}'` | Per-evaluator production scores: `{"eval_name": {"avg_score": 0.85, "trace_count": 6}}` |
| `staging_scores` | JSONB | NULL | `'{}'` | Per-evaluator staging scores (same structure) |
| `production_overall_avg` | DOUBLE PRECISION | NULL | — | Overall average across all production evaluators |
| `staging_overall_avg` | DOUBLE PRECISION | NULL | — | Overall average across all staging evaluators |

#### Result & Status

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `result` | TEXT | NULL | — | Verdict: `passed`, `failed`, or `inconclusive` |
| `status` | TEXT | NOT NULL | `'pending'` | Current status: `pending`, `running`, `scoring`, `comparing`, `completed`, `failed` |
| `error_message` | TEXT | NULL | — | Error details if status is `failed` |

#### Tracking

| Column | Type | Nullable | Default | Description |
|--------|------|----------|---------|-------------|
| `user_id` | TEXT | NULL | — | User who triggered the optimization run |
| `created_at` | TIMESTAMPTZ | NULL | `NOW()` | Row creation timestamp |
| `updated_at` | TIMESTAMPTZ | NULL | `NOW()` | Auto-updated by trigger |

### Indexes

| Index Name | Column(s) | Purpose |
|------------|-----------|---------|
| `idx_ab_test_runs_opt_run_id` | `optimization_run_id` | Join to parent optimization run |
| `idx_ab_test_runs_org_id` | `organization_id` | Filter by organization |
| `idx_ab_test_runs_status` | `status` | Filter by status |
| `idx_ab_test_runs_created_at` | `created_at DESC` | List recent tests first |

### Row Level Security

RLS is enabled. Policies match those on `prompt_optimization_runs`:
- Organizations can only view/modify their own A/B test runs
- Service role has full access

### How Values Are Populated

| Stage | Method | Columns Updated |
|-------|--------|-----------------|
| **1. Create** | `ABTestTrackingService.create_ab_test_run()` | `id`, `optimization_run_id`, `organization_id`, `prompt_name`, versions, `status='running'` |
| **2. Datasets** | `ABTestTrackingService.update_datasets()` | `datasets_used` |
| **3. Experiments** | `ABTestTrackingService.update_experiment_runs()` | `production_run_ids`, `staging_run_ids`, `status='scoring'` |
| **4. Scoring** | `ABTestTrackingService.update_status('scoring')` | `status` |
| **5. Comparing** | `ABTestTrackingService.update_status('comparing')` | `status` |
| **6. Complete** | `ABTestTrackingService.update_scores_and_result()` | `production_scores`, `staging_scores`, `*_overall_avg`, `result`, `status='completed'` |
| **Error** | `ABTestTrackingService.update_status('failed')` | `status`, `error_message` |
