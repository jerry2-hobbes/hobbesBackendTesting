# Batch Scoring — Operational Notes

This short note summarizes runtime behaviors and operational controls for the batch custom-eval scoring pipeline.

- **Stale-run handling:** The service marks stale `pending`/`running` runs as `failed` (default stale window: 30 minutes) so they don't permanently block future runs. Fresh running runs detected within the freshness window return a 409 conflict to callers.

- **Trigger serialization:** REST trigger requests are serialized per-organization using a PostgreSQL transaction-scoped advisory lock (namespace `custom_eval_scoring_trigger`) to avoid check+insert races when creating placeholder run rows.

- **Run phases & metadata:** The pipeline persists a small `phase` and timestamp into `custom_eval_scoring_runs.extra_metadata` (e.g., `fetching_traces`, `scoring_traces`) so callers can poll run rows for progress. A fallback metadata write path uses a fresh DB session when the primary session is unhealthy.

- **Watermark (CDC) behavior:** The schedule row (`custom_eval_scoring_schedules.last_run_at`) is the per-org time-based watermark used as the `since` cursor when fetching new traces. Normal (non-targeted) runs advance the watermark on successful completion; targeted runs (triggered with explicit `trace_ids`, e.g. optimizer preflight) do not advance the watermark.

- **Fetch limits & targeted runs:** Date-range CDC fetches are capped by `max_traces` (default 200) passed to the trace fetcher. Targeted runs with explicit `trace_ids` bypass the date-range path and fetch only those IDs.

- **Preflight vs numeric threshold:** The optimizer preflight triggers batch scoring only for traces that lack *any* `custom::` scores (presence check). After batch scoring posts scores, preflight re-fetches normalized 0–1 scores and applies the configured `score_threshold` to recompute which evaluator results are considered "low" for the optimization pipeline.

- **Observability:** Use the runs API (`GET /api/evals/custom-eval-scoring/{org_id}/runs/{run_id}`) to inspect run-level metadata, phase, counters, and any error messages.

Files to inspect for implementation details:

- `backend/evals/batch_scoring_service.py` — concurrency guard, run phases, watermark handling
- `backend/evals/batch_scoring_router.py` — trigger serialization and API behavior
- `backend/prompt_optimizer/pipeline.py` — optimizer preflight integration and `score_threshold` usage

