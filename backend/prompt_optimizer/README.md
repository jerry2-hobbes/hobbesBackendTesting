# Prompt Optimization Pipeline

An automated AI-powered system for improving Langfuse prompts based on real conversation performance data.

## Overview

The Prompt Optimization Pipeline analyzes conversation traces from Langfuse, identifies patterns where the AI agent underperforms, and generates targeted improvements to the system prompt. It uses a three-agent architecture:

1. **Feedback Agent**: Analyzes low-scoring traces to identify failure patterns
2. **Correction Agent**: Proposes specific changes to address failures
3. **Rewriter Agent**: Applies changes while preserving prompt structure

## Quick Start

### Required Environment Variables

```bash
# Langfuse credentials
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://us.cloud.langfuse.com

# OpenAI
OPENAI_API_KEY=...

# Optional: model override for feedback/correction agents
# Default is gpt-5.4 if not set. Reasoning is enabled (effort: high).
PROMPT_OPTIMIZER_MODEL=gpt-5.4
PROMPT_OPTIMIZER_MAX_CONCURRENT_REQUESTS=2

# Supabase (for tracking)
SUPABASE_URL=https://xxx.supabase.co
SUPABASE_SERVICE_KEY=...
```

### Running the Pipeline

```bash
cd backend

# Run with database tracking and Langfuse upload
python -m prompt_optimizer.scripts.run_optimization \
    --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
    --since-days 30

# With database tracking but no Langfuse upload
python -m prompt_optimizer.scripts.run_optimization \
    --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
    --since-days 30 \
    --skip-upload
```

## CLI Commands and Flags

### run_optimization.py

Main pipeline execution script.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--org-id` | str | **required** | Organization UUID from the database |
| `--company-name` | str | auto-detected | Company name (fetched from organizations table if not provided) |
| `--since-days` | int | 7 | Number of days to look back for traces |
| `--since-date` | str | - | Start date in ISO format (alternative to --since-days) |
| `--threshold` | float | 0.6 | Score threshold (0-1). Traces below this are considered "low score" |
| `--min-traces` | int | 10 | Minimum low-score traces required to trigger optimization |
| `--max-traces` | int | 1000 | Maximum traces to fetch from Langfuse |
| `--max-changes` | int | 5 | Maximum number of changes to apply per run |
| `--skip-upload` | flag | False | Update database but don't upload prompt to Langfuse |
| `--show-full-diff` | flag | False | Show full prompt texts (old vs new) |

### Example Commands

```bash
# Lower threshold to catch more issues
python -m prompt_optimizer.scripts.run_optimization \
    --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
    --since-days 14 \
    --threshold 0.7 \
    --min-traces 5

# Fetch more traces for larger analysis
python -m prompt_optimizer.scripts.run_optimization \
    --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
    --since-days 60 \
    --max-traces 2000

# Preview changes (no Langfuse upload)
python -m prompt_optimizer.scripts.run_optimization \
    --org-id aaca0efd-d49a-4179-887e-89d2d7853096 \
    --since-days 30 \
    --skip-upload
```

## Helper Scripts

### list_prompts.py
List all prompts in Langfuse:
```bash
python -m prompt_optimizer.scripts.list_prompts
```

### list_evaluators.py
List all evaluators/scorers from Langfuse:
```bash
python -m prompt_optimizer.scripts.list_evaluators
```

### check_runs.py
Check recent optimization runs in the database:
```bash
python -m prompt_optimizer.scripts.check_runs
```

## How Prompt Updates Work in Langfuse

### Prompt Naming Convention

Prompts are named using a deterministic pattern:
```
sales_agent_full_{company_name}_org_{org_id_normalized}
```

Example: `sales_agent_full_demo_org_aaca0efd_d49a_4179_887e_89d2d7853096`

- `company_name`: Organization name from database, lowercased with special chars replaced by `_`
- `org_id_normalized`: Organization UUID with `-` replaced by `_`

### Version Management

When the pipeline uploads a new prompt:

1. **Version Increment**: Each upload creates a new version number (e.g., v4 → v5)
2. **Labels**: New prompts are labeled with `staging` by default (configurable via `--target-label`)
3. **Existing Prompt**: The pipeline updates the existing prompt (same name) with a new version
4. **Review Status**: Run is marked as `review` in the database until approved

### Workflow for Production Deployment

```
1. Run pipeline with --skip-upload
   → Creates optimized prompt, saves analysis to database
   → Status: "review"

2. Review the diff in the database or output file
   → Check prompt_diff column or prompt_diff_*.txt file

3. If approved, run without --skip-upload
   → Status becomes "review" after successful upload
   → New version created in Langfuse with "staging" label

4. After testing in staging, promote to production
   → Update label in Langfuse UI to "production"
```

## Database Schema

The pipeline tracks runs in the `prompt_optimization_runs` table:

| Column | Description |
|--------|-------------|
| `id` | Run UUID |
| `organization_id` | Organization being optimized |
| `prompt_name` | Langfuse prompt name |
| `status` | pending, running, completed, failed, review |
| `trace_count` | Total traces fetched |
| `low_score_count` | Traces below threshold |
| `evaluators_analyzed` | JSON of evaluator stats |
| `failure_patterns` | JSON array of identified issues |
| `changes_proposed` | JSON array of proposed changes |
| `changes_applied` | List of applied change IDs |
| `original_prompt_version` | Version before optimization |
| `new_prompt_version` | Version after optimization |
| `prompt_diff` | Unified diff of changes |
| `config` | JSON of run configuration |
| `created_at` | When run was created |
| `run_started_at` | When processing began |
| `run_completed_at` | When processing finished |

## Understanding the Output

### Console Output

```
======================================================================
PROMPT OPTIMIZATION PIPELINE
======================================================================

📋 Configuration:
   Organization: aaca0efd-d49a-4179-887e-89d2d7853096
   Score threshold: 60%
   Min failed traces: 3
   Max traces to fetch: 1000
   Max changes: 5

🚀 Starting pipeline...

======================================================================
RESULTS
======================================================================

📊 Run Summary:
   Run ID: be0c8a14-1219-47c7-a671-ad97bd73d2ae
   Status: completed
   Duration: 259.8s

📈 Traces:
   Total fetched: 500
   With low scores: 130
   Evaluators: Sales Booking Validator, Correctness, ...

🔍 Feedback Analysis:
   Failure patterns: 3
   Responsible sections: 4
     - [HIGH] Failure to Offer/Show Product Demo
     - [MEDIUM] Skipping Discovery Questions
     - [MEDIUM] Incorrect Tool/Content for Demo

✏️  Proposed Changes: 5
     - MODIFY in DISCOVERY FRAMEWORK: ...
     - MODIFY in DISCOVERY RULES: ...
     - ADD in DISCOVERY QUESTIONS: ...

📝 Rewrite Results:
   Applied: 5
   Skipped: 0
```

### Diff Output Files

After each run, a diff file is created:
```
prompt_diff_{run_id_prefix}.txt
```

Example content:
```diff
--- Original
+++ New
@@ -345,7 +345,7 @@

 ### DISCOVERY RULES

-Ask two to three questions before showing anything.
+You MUST ask two to three questions before showing anything.
```

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    Prompt Optimization Pipeline                   │
├─────────────────────────────────────────────────────────────────┤
│                                                                   │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐       │
│  │   Langfuse   │───►│    Trace     │───►│   Feedback   │       │
│  │     API      │    │   Fetcher    │    │    Agent     │       │
│  └──────────────┘    └──────────────┘    └──────────────┘       │
│         │                    │                   │               │
│         │                    │                   ▼               │
│         │              ┌─────────────┐    ┌──────────────┐       │
│         │              │   Prompt    │───►│  Correction  │       │
│         │              │   Service   │    │    Agent     │       │
│         │              └─────────────┘    └──────────────┘       │
│         │                    │                   │               │
│         │                    │                   ▼               │
│         │              ┌─────────────┐    ┌──────────────┐       │
│         │◄─────────────│   Prompt    │◄───│   Rewriter   │       │
│         │              │  Uploader   │    │    Agent     │       │
│         │              └─────────────┘    └──────────────┘       │
│         │                                                        │
│         ▼                                                        │
│  ┌──────────────┐                       ┌──────────────┐        │
│  │   Langfuse   │                       │   Supabase   │        │
│  │   (Prompt)   │                       │  (Tracking)  │        │
│  └──────────────┘                       └──────────────┘        │
│                                                                   │
└─────────────────────────────────────────────────────────────────┘
```

## A/B Testing

After uploading an optimized prompt to Langfuse (Step 8), the pipeline automatically runs an A/B test (Step 9) comparing the new staging prompt against the current production prompt.

### How It Works

1. **Dataset Discovery** — Finds all Langfuse datasets tagged with the organization's ID
2. **Experiment Execution** — For each dataset, runs two experiments:
   - Production variant: using the current production prompt
   - Staging variant: using the newly optimized prompt
3. **Custom Scoring** — Scores generated outputs with the organization's published custom evaluators
4. **Comparison** — Aggregates per-evaluator averages and computes overall scores
5. **Verdict** — Determines `passed` / `failed` / `inconclusive` based on staging vs production delta
6. **Labeling** — Tags the staging prompt in Langfuse with `ab-passed`, `ab-failed`, or `ab-inconclusive` (preserves existing labels)
7. **Persistence** — Stores full results in the `prompt_ab_test_runs` table

### Configuration

A/B testing is controlled by `ABTestConfig` (in `schemas/ab_test_models.py`):

| Parameter | Default | Range | Description |
|-----------|---------|-------|-------------|
| `max_turns` | 18 | 1–30 | Max turns per multi-turn transcript simulation |
| `max_concurrency` | 4 | 1–10 | Concurrent experiment executions |
| `score_poll_timeout_seconds` | 600 | 60–3600 | Legacy no-op; custom scoring does not poll Langfuse scores |
| `score_poll_interval_seconds` | 15 | 5–60 | Legacy no-op; custom scoring does not poll Langfuse scores |
| `min_evaluators_per_item` | 3 | 1–20 | Legacy no-op for Langfuse score polling |
| `score_initial_delay_seconds` | 15 | 5–60 | Legacy no-op; custom scoring starts immediately |
| `inconclusive_threshold` | 0.01 | 0–0.1 | Delta below which result is inconclusive |

### Disabling A/B Tests

Set `enable_ab_test: false` in the API request to skip A/B testing:
```json
{
  "organization_id": "...",
  "start_date": "...",
  "end_date": "...",
  "enable_ab_test": false
}
```

### Pipeline Status Flow

```
pending → running → review (upload succeeded)
                  → ab_testing → ab_passed   (staging ≥ production)
                               → ab_failed   (staging < production)
                               → review       (inconclusive)
                  → failed (error)
```

### Verdict Logic

- **passed**: `staging_avg - production_avg > inconclusive_threshold`
- **failed**: `production_avg - staging_avg > inconclusive_threshold`
- **inconclusive**: `|delta| ≤ inconclusive_threshold` or insufficient data

### Langfuse Labels

The A/B test adds a label to the staging prompt version **without removing existing labels**:
- `ab-passed` — Staging outperforms production
- `ab-failed` — Production outperforms staging
- `ab-inconclusive` — No significant difference or insufficient data

### API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/runs/{run_id}/ab-test` | Get A/B test result for an optimization run |
| `GET` | `/ab-tests/{ab_test_id}` | Get a specific A/B test by ID |
| `GET` | `/ab-tests?org_id=...` | List A/B tests for an organization |

### Database Table

The `prompt_ab_test_runs` table stores A/B test results. See [PROMPT_OPTIMIZATION_RUNS_TABLE.md](../../docs/PROMPT_OPTIMIZATION_RUNS_TABLE.md#ab-test-runs-table) for full schema.

### Key Files

| File | Purpose |
|------|---------|
| `services/ab_test_service.py` | Main orchestrator (experiments, scoring, verdict, tagging) |
| `services/ab_test_tracking.py` | asyncpg CRUD for `prompt_ab_test_runs` table |
| `schemas/ab_test_models.py` | Pydantic models (`ABTestConfig`, `ABTestResult`, etc.) |

## Troubleshooting

### "No traces found in the specified date range"
- Verify the organization has Langfuse traces
- Check if traces have the correct `organization_id` in their metadata
- Verify traces are being tagged with the organization's `organization_id` during production

### "Insufficient low-score traces"
- Lower `--min-traces` requirement
- Increase `--threshold` to catch more issues
- Extend date range with `--since-days`

### "Failed to get organization name"
- Ensure organization exists in the `organizations` table
- Verify `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` are set

### "Prompt not found in Langfuse"
- Check if the prompt exists with `list_prompts.py`
- The pipeline will create a new prompt if none exists

## Understanding Diff Output

When the pipeline generates changes, it shows a unified diff format:

```diff
--- Original
+++ New
@@ -345,7 +345,7 @@

 ### DISCOVERY RULES

-Ask two to three questions before showing anything.
+You MUST ask two to three questions before showing anything.
```

### What the `@@` symbols mean

The `@@ -345,7 +345,7 @@` is called a **hunk header** in unified diff format:

| Part | Meaning |
|------|---------|
| `-345,7` | In the **original** file, starting at line 345, showing 7 lines of context |
| `+345,7` | In the **new** file, starting at line 345, showing 7 lines of context |

The numbers after the comma indicate how many lines are included in that chunk (including context lines, not just changes).

### Line prefixes

| Prefix | Meaning |
|--------|---------|
| `-` | Line was **removed** from the original |
| `+` | Line was **added** in the new version |
| ` ` (space) | Line is **unchanged** (context) |

## Key Flags Explained

### `--skip-upload`

Updates the database with trace analysis and proposed changes, but does not upload the new prompt version to Langfuse. Use this to review what the pipeline would change before committing.

### `--skip-upload` vs Full Run

| Flag | Database Updated? | Langfuse Updated? | Use Case |
|------|-------------------|-------------------|----------|
| (none) | ✅ Yes | ✅ Yes | Full production run |
| `--skip-upload` | ✅ Yes | ❌ No | Review changes before uploading |

## Evaluator Management

Evaluators are the Langfuse scorers that rate each conversation trace. The pipeline uses a **static evaluator list** instead of fetching from Langfuse every time.

### Why static?
- **Performance**: No API call needed on each pipeline run
- **Consistency**: Same evaluators used across runs
- **Control**: You decide when to sync new evaluators

### Managing Evaluators

```bash
# List evaluators from static config (no API call)
python -m prompt_optimizer.scripts.list_evaluators

# List evaluators directly from Langfuse API
python -m prompt_optimizer.scripts.list_evaluators --from-langfuse

# Check if local config matches Langfuse
python -m prompt_optimizer.scripts.sync_evaluators --check

# Update local config from Langfuse
python -m prompt_optimizer.scripts.sync_evaluators --update
```

### Evaluator Types

| Type | Example | Description |
|------|---------|-------------|
| `dataset` | `Call-to-Action Execution Quality Dataset` | Evaluated on dataset items |
| `traces` | `Call-to-Action Execution Quality Traces` | Evaluated on live traces |
| `other` | `Sales Booking Validator` | General evaluators |

## Prompt Config

When uploading prompts to Langfuse, the pipeline automatically includes a **config** object with metadata:

```json
{
  "source": "prompt-optimizer",
  "organization_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
  "company_name": "Demo",
  "optimization_run_id": "abc123..."
}
```

This config is stored with the prompt in Langfuse and helps track:
- Which organization the prompt belongs to
- That it was created by the optimizer (vs manual creation)
- Which optimization run created it

## DB Persistence of Optimizer Changes

When the optimizer produces an approved prompt and it is applied (via `_apply_reviewed_prompt_and_validate`), the modified COMPANY and HYBRID section content is automatically written back to the corresponding `sales_agents` DB fields. This ensures that the DB remains the single source of truth and that optimizer changes survive subsequent `sync_sales_agent_prompt_snapshot()` rebuilds.

### How It Works

1. **Section extraction**: The approved prompt is parsed into sections using `PromptService.parse_sections()` and compared against the original prompt.
2. **Field mapping**: Each modified section is matched to its `SectionPolicy`. If the section has a `company_field` and is of type COMPANY or HYBRID, the company-owned content is extracted.
3. **DB update**: The extracted content is written to the matching `sales_agents` DB column via `SalesAgentRepository`.

### Section Types and Writeback Behavior

| Section Type | Writeback? | Extraction Logic |
|-------------|-----------|------------------|
| COMPANY | Yes | Full section content (minus markdown header) |
| HYBRID | Yes | Content after `### COMPANY-SPECIFIC INSTRUCTIONS` separator only |
| LOCKED | Never | Skipped entirely |

### Precedence Rules

- **Manual edits win**: If a user manually updates a DB field after the optimizer has written to it, the manual edit takes effect on the next snapshot rebuild.
- **Knowledge pipeline wins**: Knowledge pipeline updates write directly to DB fields, so they will overwrite optimizer changes for the same field.
- **Last writer wins**: Both the optimizer and manual edits write to the same DB fields, so whichever writes last is what the next snapshot rebuild will use.

### Special Case: Opening Override

The `get_opening_override` section remains prompt-managed and does not have a `company_field` mapping. Optimizer changes to this section are preserved via org prompt snapshot rebuilds rather than DB writeback.

### Key Files

| File | Purpose |
|------|---------|
| `services/prompt_to_db_extractor.py` | Extracts modified section content and maps to DB fields |
| `../../evals/optimization_workflow_service.py` | Calls the extractor after Langfuse upload and writes to DB |
| `../../services/prompt_section_policy.py` | Defines section policies and company_field mappings |

## Development

### Running Tests
```bash
cd backend
pytest prompt_optimizer/tests/
```

### Project Structure
```
prompt_optimizer/
├── agents/
│   ├── feedback_agent.py      # Identifies failure patterns
│   ├── correction_agent.py    # Proposes changes
│   └── rewriter_agent.py      # Applies changes
├── config/
│   ├── __init__.py
│   └── evaluators.py          # Static evaluator list (sync with sync_evaluators.py)
├── services/
│   ├── prompt_service.py      # Prompt parsing/building
│   ├── prompt_uploader.py     # Langfuse upload with config
│   ├── trace_fetcher.py       # Langfuse trace/score fetching
│   ├── tracking_service.py    # Supabase run tracking
│   ├── ab_test_service.py     # A/B test orchestrator
│   └── ab_test_tracking.py    # A/B test DB operations (asyncpg)
├── schemas/
│   ├── models.py              # Pipeline Pydantic models
│   └── ab_test_models.py      # A/B test Pydantic models
├── scripts/
│   ├── run_optimization.py    # Main CLI
│   ├── check_runs.py          # View recent runs
│   ├── list_prompts.py        # List Langfuse prompts
│   ├── list_evaluators.py     # List evaluators (static or from Langfuse)
│   └── sync_evaluators.py     # Sync evaluator list from Langfuse
├── pipeline.py                # Main orchestration (Steps 1-9)
├── api_schemas.py             # API request/response schemas
├── router.py                  # FastAPI endpoints
├── config.py                  # Configuration
└── README.md                  # This file
```
