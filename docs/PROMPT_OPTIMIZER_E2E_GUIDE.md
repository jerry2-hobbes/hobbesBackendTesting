# Prompt Optimization Pipeline — E2E Testing & Operations Guide

This document explains how to run the full prompt optimization pipeline end-to-end, including A/B testing. It covers the pipeline architecture, configuration, execution, result verification, and troubleshooting.

---

## Table of Contents

1. [Pipeline Overview](#pipeline-overview)
2. [Prerequisites](#prerequisites)
3. [Quick Start — Running the E2E Script](#quick-start--running-the-e2e-script)
4. [Pipeline Steps in Detail](#pipeline-steps-in-detail)
5. [Configuration Reference](#configuration-reference)
6. [A/B Testing Deep Dive](#ab-testing-deep-dive)
7. [Verifying Results](#verifying-results)
8. [Running via the API](#running-via-the-api)
9. [Troubleshooting](#troubleshooting)
10. [E2E Test Run History](#e2e-test-run-history)

---

## Pipeline Overview

The prompt optimization pipeline is a 9-step automated system that:

1. Fetches conversation traces from Langfuse
2. Identifies low-scoring traces using evaluator scores
3. Uses AI agents (Gemini) to analyze failure patterns
4. Proposes and applies targeted changes to the prompt
5. Uploads the optimized prompt to Langfuse with a "staging" label
6. Runs A/B experiments comparing production vs staging prompts
7. Tags the result (passed/failed/inconclusive) in Langfuse

```
┌─────────────────────────────────────────────────────────────────────┐
│                   PROMPT OPTIMIZATION PIPELINE                      │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  Step 1: Create Run (DB)                                           │
│     ↓                                                              │
│  Step 2: Determine Date Range                                      │
│     ↓                                                              │
│  Step 3: Fetch Traces + Scores from Langfuse                       │
│     ↓                                                              │
│  Step 4: Check Min Low-Score Threshold                             │
│     ↓ (exit early if insufficient)                                 │
│  Step 5: Fetch Production Prompt from Langfuse                     │
│     ↓                                                              │
│  Step 6: Feedback Agent (Gemini) — Analyze Failure Patterns        │
│     ↓                                                              │
│  Step 7: Correction Agent (Gemini) — Propose Changes               │
│     ↓                                                              │
│  Step 8: Rewriter Agent — Apply Changes to Prompt                  │
│     ↓                                                              │
│  Step 9: Upload to Langfuse (staging label)                        │
│     ↓                                                              │
│  Step 10: A/B Test (optional)                                      │
│     ├── Run experiments on all org datasets                        │
│     ├── Poll for evaluator scores                                  │
│     ├── Compare production vs staging averages                     │
│     └── Tag prompt (ab-passed / ab-failed / ab-inconclusive)       │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘
```

**Key Files:**

| File | Purpose |
|------|---------|
| `prompt_optimizer/pipeline.py` | Main 9-step orchestrator |
| `prompt_optimizer/router.py` | FastAPI API endpoint |
| `prompt_optimizer/services/trace_fetcher.py` | Langfuse trace + score fetching |
| `prompt_optimizer/services/prompt_service.py` | Prompt lookup and parsing |
| `prompt_optimizer/services/prompt_uploader.py` | Upload to Langfuse |
| `prompt_optimizer/services/tracking_service.py` | DB persistence |
| `prompt_optimizer/services/ab_test_service.py` | A/B test orchestrator |
| `prompt_optimizer/services/ab_test_tracking.py` | A/B test DB persistence |
| `prompt_optimizer/agents/feedback_agent.py` | Failure pattern analysis |
| `prompt_optimizer/agents/correction_agent.py` | Change proposal generation |
| `prompt_optimizer/agents/rewriter_agent.py` | Apply changes to prompt text |
| `prompt_optimizer/schemas/models.py` | Core Pydantic models |
| `prompt_optimizer/schemas/ab_test_models.py` | A/B test Pydantic models |

---

## Prerequisites

### Environment Setup

1. **Python 3.11+** with virtual environment:
   ```bash
   cd backend
   python -m venv ../.venv
   ../.venv/Scripts/activate  # Windows
   # or: source ../.venv/bin/activate  # Linux/Mac
   pip install -e .
   ```

2. **Environment variables** — create `.env` in both root and `backend/` directories:

   | Variable | Required | Description |
   |----------|----------|-------------|
   | `GEMINI_API_KEY` | Yes | Google AI API key for Gemini 2.5 Flash |
   | `SUPABASE_DB_HOST` | Yes | PostgreSQL host |
   | `SUPABASE_DB_USER` | Yes | PostgreSQL user |
   | `SUPABASE_DB_PASSWORD` | Yes | PostgreSQL password |
   | `SUPABASE_DB_PORT` | No | PostgreSQL port (default: 6543) |
   | `SUPABASE_DB_NAME` | No | Database name (default: postgres) |
   | `LANGFUSE_PUBLIC_KEY` | Yes | Langfuse public key |
   | `LANGFUSE_SECRET_KEY` | Yes | Langfuse secret key |
   | `LANGFUSE_HOST` | No | Langfuse host (default: https://us.cloud.langfuse.com) |

3. **Database tables** must exist:
   - `prompt_optimization_runs` — tracks pipeline runs
   - `prompt_ab_test_runs` — tracks A/B test comparisons
   - See `PROMPT_OPTIMIZATION_RUNS_TABLE.md` for schemas

4. **Langfuse requirements**:
   - Organization must have a prompt with a `production` label
   - At least one dataset with `metadata.organization_id` matching the org ID
   - A published custom evaluator set for the organization

---

## Quick Start — Running the E2E Script

### Using the E2E Script

The simplest way to run the full pipeline is via the pre-built E2E script:

```bash
cd backend
..\.venv\Scripts\python.exe scripts/run_e2e_pipeline.py   # Windows
# or: ../.venv/bin/python scripts/run_e2e_pipeline.py      # Linux/Mac
```

### Configuring the Script

Edit the configuration section at the top of `scripts/run_e2e_pipeline.py`:

```python
# ═══════════════════════════════════════════════════════
# Configuration — edit these for your run
# ═══════════════════════════════════════════════════════

ORG_ID = "aaca0efd-d49a-4179-887e-89d2d7853096"   # Organization UUID
DATASET_NAME = "Hobbes Sales Agent v1"              # Target dataset
MAX_TRACES = 200           # Max traces to fetch from Langfuse
ENABLE_AB_TEST = True      # Run A/B test after optimization
SCORE_THRESHOLD = 0.6      # Traces below 60% are "low"
MIN_FAILED_TRACES = 5      # Minimum to proceed with optimization
MAX_CHANGES = 5            # Max prompt changes per run
LOOKBACK_DAYS = 30         # How far back to fetch traces
```

### What to Expect

| Phase | Duration | What Happens |
|-------|----------|--------------|
| Trace Fetching | 1-3 min | Fetches up to `MAX_TRACES` traces + scores from Langfuse |
| AI Agents | 1-2 min | Feedback → Correction → Rewriter agents analyze and propose changes |
| Prompt Upload | ~5 sec | New prompt version uploaded to Langfuse with staging label |
| A/B Experiments | 10-20 min | Runs both prompt variants against all org datasets |
| Custom Scoring | varies | Scores experiment outputs with published custom evaluators |
| **Total** | **15-30 min** | Full pipeline with A/B testing |

### Output Logging

The script logs to both console and `scripts/e2e_pipeline_output.log`. The final summary looks like:

```
========================================================================
  PIPELINE RESULT SUMMARY
========================================================================
  Run ID          : 28f53d34-d297-489b-9625-a76785c5c2bd
  Status          : ab_passed
  Prompt name     : demo_agent_full_demo_org_aaca0efd_...
  Traces fetched  : 198
  Low-score traces: 168
  Duration        : 26.5 min
  AB Test verdict : passed
  Production avg  : 66.56
  Staging avg     : 70.90
  Per-evaluator breakdown:
    Agentic Flow Control Dataset       prod=66.60  staging=75.10  delta=+8.50
    Call-to-Action Execution Quality   prod=68.30  staging=77.80  delta=+9.50
    ...
========================================================================
```

---

## Pipeline Steps in Detail

### Step 1: Create Tracking Run

Creates a record in `prompt_optimization_runs` with status `pending`.

- Looks up organization name from DB
- Finds the Langfuse prompt name via `PromptService.find_org_prompt_name()`
- Generates a UUID for the run

### Step 2: Determine Date Range

- Uses `since_date` from config if provided
- Otherwise, looks up the last completed run's date from DB
- Falls back to 7 days ago if no prior runs exist
- `until_date` defaults to now

### Step 3: Fetch Traces with Scores

- Calls Langfuse API (`lf.api.trace.list()`) with date filters
- Fetches scores for each trace (`lf.api.score_v_2.get()`)
- Filters by `organization_id` in trace metadata (primary) or `company_name` (fallback)
- Identifies traces where at least one evaluator score is below `score_threshold`
- Respects `max_traces` limit

### Step 4: Check Minimum Threshold

- If `low_score_count < min_failed_traces`, pipeline exits early
- Status set to `completed` with a warning message
- No AI agents are invoked

### Step 5: Fetch Production Prompt

- Gets the current `production`-labeled prompt from Langfuse
- Parses it into sections for targeted analysis

### Step 6: Feedback Agent

- Gemini 2.5 Flash analyzes the low-scoring traces
- Identifies recurring failure patterns
- Maps patterns to specific prompt sections
- Output: `FeedbackOutput` with failure patterns and responsible sections

### Step 7: Correction Agent

- Takes feedback output + original prompt
- Proposes specific, targeted changes (up to `max_changes`)
- Constrained by `max_change_scope_percent`
- Output: `CorrectionOutput` with change directives

### Step 8: Rewriter Agent

- Applies the proposed changes to the actual prompt text
- Validates the result
- Produces a diff summary
- Output: `RewriterOutput` with updated prompt text

### Step 9: Upload to Langfuse

- Creates a new version of the same prompt with label `staging`
- Metadata includes the `optimization_run_id`
- The original prompt retains its `production` label

### Step 10: A/B Test (Optional)

When `enable_ab_test=True`, runs a full comparison:

1. **Discover datasets**: Finds all Langfuse datasets with matching `organization_id` in metadata
2. **Run experiments**: For each dataset, runs both production and staging prompts through multi-turn transcript generation
3. **Run custom scores**: Scores experiment outputs with the organization's published custom evaluators
4. **Compare**: Calculates per-evaluator and overall averages
5. **Verdict**: staging > production → `passed`; staging < production → `failed`; delta within threshold → `inconclusive`
6. **Tag**: Adds `ab-passed`/`ab-failed`/`ab-inconclusive` label to the staging prompt version

---

## Configuration Reference

### OptimizationConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `organization_id` | str | **required** | Organization UUID |
| `company_name` | str | None | Company name (auto-fetched from DB if not provided) |
| `since_date` | datetime | None | Start date for traces (defaults to last run date or 7 days ago) |
| `until_date` | datetime | None | End date for traces (defaults to now) |
| `score_threshold` | float | 0.6 | Score below this = "low" (0-1 scale) |
| `min_failed_traces` | int | 10 | Minimum low-score traces to proceed |
| `max_changes` | int | 5 | Maximum changes per run (1-20) |
| `max_change_scope_percent` | float | 20.0 | Maximum % of prompt to modify (1-50) |
| `target_label` | str | "staging" | Langfuse label for the new prompt version |
| `evaluators_to_include` | list[str] | None | Only analyze these evaluators |
| `evaluators_to_exclude` | list[str] | None | Exclude these evaluators |
| `max_traces` | int | 1000 | Maximum traces to fetch (1-10000) |
| `enable_ab_test` | bool | True | Run A/B test after optimization |
| `user_id` | str | None | User who triggered the run |

### ABTestConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `max_turns` | int | 18 | Max turns per transcript simulation |
| `max_concurrency` | int | 2 | Concurrent experiment executions |
| `score_poll_timeout_seconds` | int | 600 | Max wait for evaluator scores |
| `score_poll_interval_seconds` | int | 15 | Polling interval |
| `min_evaluators_per_item` | int | 3 | Minimum scores per dataset item |
| `score_initial_delay_seconds` | int | 15 | Delay before first poll |
| `inconclusive_threshold` | float | 0.01 | Delta below this = inconclusive |

---

## A/B Testing Deep Dive

### How Experiments Work

For each organization dataset, the A/B test service:

1. Creates two experiment runs (production + staging)
2. Each experiment generates multi-turn transcripts using the prompt variant
3. Active custom evaluators score the generated outputs
4. The service aggregates custom scores immediately without polling Langfuse-hosted evaluators

### Dataset Discovery

Datasets are matched by checking `metadata.organization_id` on each Langfuse dataset. All matching datasets are used for the A/B test — not just the one specified in the config.

### Score Collection

- **Primary**: Runs active custom evaluator criteria against generated experiment outputs
- **Fallback**: If no active custom evaluator version exists, the comparison is inconclusive
- **Bounds checking**: Scores outside 0-100 range are skipped
- **Deduplication**: Scores are deduplicated by score ID

### Verdict Logic

```python
if abs(staging_avg - production_avg) <= inconclusive_threshold:
    return "inconclusive"
return "passed" if staging_avg >= production_avg else "failed"
```

### Prompt Tagging

After the verdict:
- Reads existing labels on the staging prompt version
- Removes any previous `ab-*` labels and `latest` (auto-managed by Langfuse)
- Adds `ab-passed`, `ab-failed`, or `ab-inconclusive`

---

## Verifying Results

### Check Database

#### Optimization Run

```sql
SELECT id, status, prompt_name, trace_count, low_score_count,
       original_prompt_version, new_prompt_version, run_completed_at
FROM prompt_optimization_runs
WHERE id = '<run_id>';
```

#### A/B Test Run

```sql
SELECT id, status, result, production_overall_avg, staging_overall_avg,
       datasets_used, production_scores, staging_scores
FROM prompt_ab_test_runs
WHERE optimization_run_id = '<run_id>';
```

### Check Langfuse

1. Go to **Prompts** → find the org prompt
2. Check the latest version has the `staging` label
3. Check for `ab-passed` or `ab-failed` label
4. Go to **Datasets** → check experiment runs for the datasets

### Programmatic Verification

```python
import asyncio, os, asyncpg
from dotenv import load_dotenv

load_dotenv()

async def verify(run_id: str):
    pool = await asyncpg.create_pool(
        host=os.getenv("SUPABASE_DB_HOST"),
        user=os.getenv("SUPABASE_DB_USER"),
        password=os.getenv("SUPABASE_DB_PASSWORD"),
        port=int(os.getenv("SUPABASE_DB_PORT", "6543")),
        database=os.getenv("SUPABASE_DB_NAME", "postgres"),
        statement_cache_size=0,
    )
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, status, trace_count, low_score_count "
            "FROM prompt_optimization_runs WHERE id = $1", run_id
        )
        print(f"Optimization: {dict(row)}")

        ab = await conn.fetchrow(
            "SELECT id, status, result, production_overall_avg, staging_overall_avg "
            "FROM prompt_ab_test_runs WHERE optimization_run_id = $1", run_id
        )
        print(f"AB Test: {dict(ab)}")
    await pool.close()

asyncio.run(verify("YOUR_RUN_ID_HERE"))
```

---

## Running via the API

The pipeline can also be triggered via the FastAPI endpoint:

### Endpoint

```
POST /api/prompt-optimizer/run
```

### Request Body

```json
{
  "organization_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
  "since_date": "2026-01-24T00:00:00Z",
  "until_date": "2026-02-23T00:00:00Z",
  "max_traces": 200,
  "enable_ab_test": true,
  "score_threshold": 0.6,
  "min_failed_traces": 5,
  "max_changes": 5
}
```

### Response

Returns an `OptimizationResult` JSON with all details including status, trace counts, agent outputs, and A/B test results.

### Date Validation

The API enforces a maximum date range of 30 days. If `since_date` and `until_date` span more than 30 days, the request is rejected with a 400 error.

---

## Troubleshooting

### Common Issues

| Issue | Cause | Fix |
|-------|-------|-----|
| "Insufficient low-score traces" | Not enough traces below threshold in the date range | Lower `min_failed_traces`, increase `LOOKBACK_DAYS`, or lower `score_threshold` |
| "Could not fetch prompt" | No prompt found with `production` label in Langfuse | Create a prompt with the `production` label in Langfuse |
| "No datasets found" | No Langfuse datasets have matching `organization_id` in metadata | Add `organization_id` to dataset metadata in Langfuse |
| Transcript generation errors | Gemini returns empty response for some items | Non-fatal — the experiment continues with other items. Retries happen automatically |
| Score poll timeout | Langfuse evaluators slow to process | Increase `score_poll_timeout_seconds` in ABTestConfig |
| "Database credentials not configured" | Missing `SUPABASE_DB_*` env vars | Check `.env` file has all DB vars |

### Langfuse SDK Gotchas

- **Label 'latest'**: Never include in labels — Langfuse auto-manages it. The code already filters it.
- **Score bounds**: Scores can occasionally exceed 0-100. Already handled with bounds checking.
- **Score dedup**: Observation-level scores are included in trace score queries. Already deduplicated by score ID.

### Logs

The E2E script logs to:
- **Console**: Real-time output
- **File**: `backend/scripts/e2e_pipeline_output.log`

For API runs, check the server logs.

---

## E2E Test Run History

| Date | Run ID | Duration | Status | Traces | AB Verdict | Prod Avg | Staging Avg |
|------|--------|----------|--------|--------|------------|----------|-------------|
| 2026-02-23 | `28f53d34-d297-489b-9625-a76785c5c2bd` | 26.5 min | ab_passed | 198 (168 low) | **passed** | 66.56 | 70.90 |

### Run Details: 2026-02-23

**Configuration:**
- Organization: `aaca0efd-d49a-4179-887e-89d2d7853096` (demo)
- Max traces: 200
- Score threshold: 0.6
- Lookback: 30 days

**Pipeline Results:**
- Feedback Agent: 3 failure patterns across 6 prompt sections
- Correction Agent: 5 changes proposed
- Rewriter Agent: 5 applied, 0 skipped
- New prompt version: 4 (label: staging)

**A/B Test Results (4 datasets, 10 items total):**

| Evaluator | Production | Staging | Delta |
|-----------|-----------|---------|-------|
| Agentic Flow Control | 66.60 | 75.10 | +8.50 (+12.8%) |
| Call-to-Action Execution Quality | 68.30 | 77.80 | +9.50 (+13.9%) |
| Discovery Execution Integrity | 39.00 | 26.50 | -12.50 (-32.0%) |
| Dynamic Adaptation Capability | 79.60 | 83.70 | +4.10 (+5.2%) |
| Grounding & Guardrail Compliance | 97.60 | 98.00 | +0.40 (+0.4%) |
| Intent Progression Management | 66.10 | 74.00 | +7.90 (+11.9%) |
| Problem Signal Understanding | 63.50 | 69.20 | +5.70 (+9.0%) |
| Question Handling & Focus Recovery | 63.60 | 71.70 | +8.10 (+12.7%) |
| Reasoning-to-Workflow Alignment | 61.30 | 65.80 | +4.50 (+7.3%) |
| Response Precision & Brevity | 60.00 | 67.20 | +7.20 (+12.0%) |
| **Overall** | **66.56** | **70.90** | **+4.34 (+6.5%)** |

Staging outperformed production on 9 of 10 evaluators. Only "Discovery Execution Integrity" regressed.
