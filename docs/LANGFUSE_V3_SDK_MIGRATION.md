# Langfuse v3 SDK Migration

This document describes the migration from raw HTTP REST API calls to the Langfuse v3 SDK typed API clients throughout the codebase.

## Overview

All Langfuse API interactions now use the **Langfuse v3 SDK** (version 3.12.1+) exclusively. Previously, several modules used raw `httpx` HTTP calls with manual Basic Auth headers to access Langfuse REST endpoints (e.g., `/api/public/v2/scores`, `/api/public/traces`). These have been replaced with the SDK's typed API clients.

## SDK Access Pattern

The Langfuse v3 SDK exposes two levels of API access:

### High-Level SDK Methods

```python
from langfuse import Langfuse

lf = Langfuse(public_key=..., secret_key=..., host=...)

# Prompts
lf.get_prompt(name, label="production")
lf.create_prompt(name=..., prompt=..., type="text", labels=[...])
lf.update_prompt(name=..., version=..., new_labels=[...])

# Datasets
lf.get_dataset(name)
lf.get_dataset_run(dataset_name, run_name)
lf.get_dataset_runs(dataset_name)

# Scoring
lf.create_score(name=..., value=..., trace_id=...)

# Experiments
dataset.run_experiment(name=..., task=..., evaluators=[...])
```

### Low-Level Typed API Clients

For operations not covered by high-level methods (listing, filtering, pagination), the SDK provides typed resource clients via `lf.api` (sync) and `lf.async_api` (async):

```python
# Sync access
lf.api.trace.list(page=1, limit=100, from_timestamp=..., to_timestamp=...)
lf.api.trace.get(trace_id)
lf.api.score_v_2.get(trace_id=..., limit=100, page=1)
lf.api.prompts.list(limit=100)
lf.api.datasets.list()
lf.api.datasets.get_run(dataset_name, run_name)
lf.api.observations.get_many(trace_id=...)

# Async access (same methods, awaitable)
await lf.async_api.trace.list(...)
await lf.async_api.score_v_2.get(...)
```

### Response Structure

All list/paginated responses follow the same pattern:
- `.data` — List of typed objects (e.g., `TraceWithDetails`, `GetScoresResponseData_Numeric`)
- `.meta` — Pagination metadata (`MetaResponse`)

Data objects use Python attributes (not dict keys):
```python
response = lf.api.trace.list(limit=10)
for trace in response.data:
    print(trace.id, trace.name, trace.metadata, trace.tags)

response = lf.api.score_v_2.get(trace_id="...")
for score in response.data:
    print(score.name, score.value, score.observation_id, score.comment)
```

## Files Migrated

### 1. `backend/prompt_optimizer/services/trace_fetcher.py`

**Before:** Used `httpx.AsyncClient` with manual Basic Auth headers.

**After:** Uses `Langfuse` instance with `lf.api.*` typed clients (sync).

| Method | Old (v2 REST) | New (v3 SDK) |
|--------|---------------|--------------|
| `get_all_evaluators()` | `GET /api/public/v2/scores` with pagination | `lf.api.score_v_2.get(limit=100, page=N)` |
| `fetch_traces()` | `GET /api/public/traces` with date params | `lf.api.trace.list(from_timestamp=..., to_timestamp=...)` |
| `get_scores_for_trace()` | `GET /api/public/v2/scores?traceId=X` | `lf.api.score_v_2.get(trace_id=X)` |

**Key changes:**
- Removed `_get_auth_header()` method
- Added lazy-initialized `self.langfuse` property
- Removed `import httpx` and `import base64`
- SDK handles auth internally via constructor params

### 2. `backend/evaluators/langfuse_evaluator_service.py`

**Before:** Used `httpx.Client` (sync) with module-level `_get_langfuse_credentials()` and `_get_api_auth_header()` helpers.

**After:** Uses `_get_langfuse_client().api.*` typed clients.

| Function | Old (v2 REST) | New (v3 SDK) |
|----------|---------------|--------------|
| `_fetch_recent_scores()` | `GET /api/public/v2/scores?limit=N` | `client.api.score_v_2.get(limit=N)` |
| `list_datasets()` | `GET /api/public/v2/datasets` | `client.api.datasets.list()` |
| `list_prompts()` | `GET /api/public/v2/prompts` | `client.api.prompts.list()` |
| `get_dataset_run_items()` | Multiple REST endpoints + fallback | `client.api.datasets.get_run(name, run)` |
| `get_scores_from_traces()` | `GET /api/public/traces?limit=50` | `client.api.trace.list(limit=50)` |
| `get_all_scores_for_trace()` | `GET /api/public/v2/scores?traceId=X` + observations fallback | `client.api.score_v_2.get(trace_id=X)` + `client.api.observations.get_many(trace_id=X)` |
| `get_trace_scores()` | `GET /api/public/v2/scores?traceId=X` | `client.api.score_v_2.get(trace_id=X)` |

**Key changes:**
- Removed `_get_langfuse_credentials()` and `_get_api_auth_header()` helpers
- Removed `import httpx` and `import base64`
- `get_dataset_run_items()` simplified — SDK's `datasets.get_run()` replaces trying multiple REST URL formats

### 3. `backend/prompt_optimizer/services/prompt_service.py`

**Before:** `find_org_prompt_name()` used inline `httpx.get()` with manual Basic Auth.

**After:** Uses `Langfuse` instance with `client.api.prompts.list(limit=100)`.

### 4. `backend/prompt_optimizer/scripts/list_prompts.py`

**Before:** Utility script using `httpx.AsyncClient` with manual auth.

**After:** Uses `Langfuse` instance with `client.api.prompts.list(limit=100)`.

## What Was NOT Migrated

The following files use `httpx` for **non-Langfuse** purposes and were intentionally left unchanged:

- `webhooks/service.py` — Webhook HTTP calls
- `services/storage_service.py` — Storage API calls
- `phone/services/*.py` — Various phone service HTTP calls
- `email_checker/service.py` — Email verification API
- `common/geo_utils.py` — Geolocation API
- `scripts/test_conversation_tracing.py` — Test helper (not production code)

## Available Typed Resource Clients

Reference of all typed resource clients on `lf.api` / `lf.async_api`:

| Client | Methods | Description |
|--------|---------|-------------|
| `trace` | `list()`, `get()`, `delete()`, `delete_multiple()` | Trace management |
| `score_v_2` | `get()`, `get_by_id()` | Score querying (v2 format) |
| `prompts` | `list()`, `get()`, `create()`, `delete()` | Prompt management |
| `datasets` | `list()`, `get()`, `create()`, `get_run()`, `get_runs()`, `delete_run()` | Dataset management |
| `dataset_run_items` | `list()`, `create()` | Dataset run item management |
| `observations` | `get()`, `get_many()` | Observation querying |

## Testing the Migration

After migration, verify the SDK works:

```python
from langfuse import Langfuse

lf = Langfuse()  # Uses env vars

# Test trace listing
traces = lf.api.trace.list(limit=5)
print(f"Found {len(traces.data)} traces")

# Test score fetching
scores = lf.api.score_v_2.get(limit=5)
print(f"Found {len(scores.data)} scores")

# Test prompt listing
prompts = lf.api.prompts.list()
print(f"Found {len(prompts.data)} prompts")
```
