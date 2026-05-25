# Custom Evaluator Management — Architecture & Developer Guide

This document describes the architecture, file layout, data flow, and extension
points for the **Custom Evaluator Management** feature.

---

## Overview

The Custom Evaluator Management system lets organisations create, version,
execute, and manage **LLM-as-a-Judge** evaluators entirely from plain-English
descriptions. A Gemini-powered builder agent converts descriptions into
structured judge prompts, which are stored with automatic version history and
optionally synchronised to Langfuse as score configs.

---

## File Layout

```
backend/
├── evaluators/
│   ├── __init__.py                    # Public exports
│   ├── evaluator_builder_agent.py     # Gemini builder (description → criteria)
│   ├── evaluator_schemas.py           # Pydantic request/response schemas
│   ├── org_evaluator_service.py       # Orchestration service (CRUD + sync)
│   ├── custom_evaluators.py           # EvaluatorRunner + factory functions
│   └── langfuse_evaluator_service.py  # Langfuse client helper (pre-existing)
├── evals/
│   └── evaluator_router.py            # FastAPI CRUD + test + sync endpoints
├── db/
│   ├── models/
│   │   └── evaluator_models.py        # SQLAlchemy: EvaluatorTemplate, EvaluatorRegistry
│   └── repositories/
│       └── evaluator_repository.py    # DB queries: version mgmt, org scoping, upsert
supabase/
└── migrations/
    └── 20260228000000_create_evaluator_tables.sql
docs/
├── EVALS_API.md                       # Updated: Custom Evaluator endpoint docs
└── CUSTOM_EVALUATOR_ARCHITECTURE.md   # This file
```

---

## Data Model

### evaluator_templates

Stores LLM-as-a-Judge prompt templates with **automatic version history**.

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | `gen_random_uuid()` |
| `name` | VARCHAR(255) | Evaluator name |
| `version` | INTEGER | Auto-incremented per (org, name) |
| `organization_id` | UUID FK → organizations | NOT NULL |
| `user_description` | TEXT | Original plain-English input |
| `judge_prompt` | TEXT | Full rendered judge prompt |
| `scoring_rubric` | TEXT | Rubric guidance section |
| `output_schema` | JSONB | Expected response shape (score + reasoning) |
| `model` | VARCHAR(100) | Gemini model name |
| `temperature` | FLOAT | LLM temperature |
| `variables` | JSONB | Template variables (default: `["transcript"]`) |
| `is_active` | BOOLEAN | Only one active per (org, name) |
| `created_by_user_id` | UUID FK → users | Nullable |
| `created_at / updated_at` | TIMESTAMPTZ | Auto-managed |

**Constraints:** `UNIQUE (organization_id, name, version)` — prevents duplicate versions.

### evaluator_registry

Single source of truth for **all** evaluators per org (Langfuse-hosted + custom).

| Column | Type | Notes |
|--------|------|-------|
| `id` | UUID PK | |
| `organization_id` | UUID FK → organizations | NULL for global/Langfuse evaluators |
| `name` | VARCHAR(255) | Display name |
| `slug` | VARCHAR(255) | URL-safe identifier |
| `evaluator_type` | VARCHAR(32) | `'langfuse'` or `'custom'` |
| `scope` | VARCHAR(32) | `'traces'`, `'dataset'`, or `'both'` |
| `score_type` | VARCHAR(20) | `'NUMERIC'`, `'BOOLEAN'`, `'CATEGORICAL'` |
| `template_id` | UUID FK → evaluator_templates | Only set for custom evaluators |
| `langfuse_config_id` | VARCHAR(255) | Langfuse score config ID |
| `is_active` | BOOLEAN | Enabled/disabled |
| `is_archived` | BOOLEAN | Soft-delete flag |
| `weight` | FLOAT | Relative importance (default: 1.0) |
| `categories` | JSONB | For CATEGORICAL score types |

**Constraints:** `UNIQUE (organization_id, slug)`, partial unique index on `slug WHERE organization_id IS NULL`.

---

## Request Flow

### Create Evaluator (POST /)

```
Client
  │
  ▼
evaluator_router.py            ─── auth check ──→ _check_auth / _check_org_access
  │
  ▼
OrgEvaluatorService.create_evaluator()
  │
  ├─1─► EvaluatorBuilderAgent.generate(description)
  │         └── Gemini API call (structured JSON output, 3-retry)
  │         └── Returns: EvaluatorBuilderOutput (name, slug, criteria, rubric, checkpoints)
  │
  ├─2─► EvaluatorBuilderAgent.build_judge_prompt(criteria, rubric)
  │         └── Inserts criteria into JUDGE_PROMPT_TEMPLATE
  │
  ├─3─► EvaluatorTemplateRepository.create_version()
  │         └── SELECT max(version) FOR UPDATE → INSERT new version → deactivate old
  │
  ├─4─► session.add(EvaluatorRegistry) → flush
  │
  └─5─► _sync_score_config()  [best-effort, via asyncio.to_thread]
            └── lf.api.score_configs.create(...)
```

### Run Evaluators (Internal: run_org_evaluators)

```
EvaluatorRunner.run_org_evaluators(org_id, transcript, trace_id)
  │
  ├── Fetch active custom evaluators from DB (EvaluatorRegistryRepository)
  │
  ├── For each evaluator (parallel via asyncio.gather):
  │     ├── Fetch linked template (EvaluatorTemplateRepository)
  │     ├── run_single(judge_prompt, transcript)
  │     │     └── Gemini API call (async, semaphore-limited, 3-retry)
  │     │     └── Returns: EvaluationResult(score, reasoning, latency_ms)
  │     └── push_score_to_langfuse()  [optional, via asyncio.to_thread]
  │
  └── Return List[EvaluationResult]
```

### Update Evaluator (PATCH /{id})

If `description` is provided in the update request:
1. Builder agent re-runs with the new description
2. New template version is created (old versions preserved)
3. Registry FK updated to point to new template
4. Old template remains in history (queryable via `get_version_history`)

---

## Key Design Decisions

### 1. Gemini Client Singleton
The `_get_gemini_client()` helper caches a single `genai.Client` instance at
module level, avoiding re-initialization on each call.

### 2. Concurrency Control
`EvaluatorRunner` initialises an `asyncio.Semaphore(MAX_CONCURRENT_EVALS)` (default: 5)
to prevent overwhelming the Gemini API during parallel evaluation. Configurable
via the `MAX_CONCURRENT_EVALS` environment variable.

### 3. Sync Langfuse Calls → asyncio.to_thread
The Langfuse v3 SDK is synchronous. All SDK calls (`lf.score()`,
`lf.api.score_configs.create()`) are wrapped in `asyncio.to_thread()` to
avoid blocking the event loop.

### 4. Template Versioning
Uses `SELECT max(version) … FOR UPDATE` to safely auto-increment versions
under concurrency. When a new version is created, all prior versions for the
same `(org_id, name)` are deactivated in a single UPDATE.

### 5. Optional Auth
Follows the `batch_router.py` pattern — requires Bearer token by default,
but can be disabled with `EVALS_ALLOW_UNAUTH=true` for local development.

### 6. Pagination
The list endpoint supports `limit` (1–500, default 100) and `offset` (default 0)
query parameters. The repository pushes `LIMIT/OFFSET` down to the SQL query.

### 7. Retry Logic
Both `EvaluatorBuilderAgent.generate()` and `EvaluatorRunner.run_single()`
implement 3-attempt retry loops for JSON decode failures (Gemini occasionally
returns truncated JSON with smaller `max_output_tokens`). All calls use
`max_output_tokens=4096`.

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GEMINI_API_KEY` | — | Google Gemini API key (or `GOOGLE_API_KEY`) |
| `MAX_CONCURRENT_EVALS` | `5` | Max parallel Gemini judge calls |
| `EVALS_ALLOW_UNAUTH` | `false` | Allow unauthenticated access to eval endpoints |

---

## Extension Points

### Adding New Template Variables
1. Update `JUDGE_PROMPT_TEMPLATE` in `evaluator_builder_agent.py` to include the new placeholder
2. Add the variable name to the `variables` list when creating the template
3. Update `EvaluatorRunner.run_single()` to accept and substitute the new variable

### Supporting New Score Types
1. Add the new type to the CHECK constraint in the migration
2. Update `EvaluatorRegistry` model's `__table_args__`
3. Update `EvaluatorCreateRequest.score_type` Literal type
4. Handle the new type in `_sync_score_config()` for Langfuse integration

### Adding Bulk Operations
The repository layer already supports batch-style queries. To add bulk
archive/activate, create methods in `EvaluatorRegistryRepository` that accept
a list of IDs and use a single `UPDATE ... WHERE id IN (...)` statement.

---

## Migration

Run the SQL migration before deploying:

```sql
-- File: supabase/migrations/20260228000000_create_evaluator_tables.sql
-- Creates: evaluator_templates, evaluator_registry
-- Includes: unique constraints, partial indexes, CHECK constraints, updated_at triggers
```

Apply via Supabase CLI:
```bash
supabase db push
```

Or manually against the database:
```bash
psql $DATABASE_URL -f supabase/migrations/20260228000000_create_evaluator_tables.sql
```
