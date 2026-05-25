# Lead Qualification Tagging & Filtering

## Overview

This feature adds automated lead qualification to voice agent sessions, tagging
each Langfuse trace with a qualification status (`qualified`, `unqualified`, or
`unknown`). The prompt optimization pipeline can then filter traces by
qualification status using Langfuse's server-side tag filtering, ensuring that
only relevant conversations feed into prompt improvement.

## Architecture

```
Voice Call Ends
       │
       ▼
┌─────────────────────────┐
│ LeadQualificationAgent  │  ← Gemini + Pydantic structured output
│  (BANT framework)       │
└────────┬────────────────┘
         │ qualification_status
         ▼
┌─────────────────────────┐
│ end_conversation_trace  │  ← tags=["qualification:qualified"]
│  (langfuse_service.py)  │
└────────┬────────────────┘
         │ trace uploaded with tags
         ▼
┌─────────────────────────┐
│  Langfuse Cloud         │  ← stores tags on trace
└────────┬────────────────┘
         │
         ▼
┌─────────────────────────┐
│ Prompt Optimizer Fetch  │  ← api.trace.list(tags=["qualification:qualified"])
│  (trace_fetcher.py)     │
└─────────────────────────┘
```

## Components

### 1. Lead Qualification Agent

**File:** `backend/phone/services/lead_qualification_agent.py`

Lightweight Gemini-powered agent that evaluates conversation transcripts using
the BANT framework (Budget, Authority, Need, Timeline).

#### Pydantic Schema

```python
class LeadQualificationResult(BaseModel):
    qualification_status: Literal["qualified", "unqualified", "unknown"]
    qualification_reason: str          # 1-2 sentence explanation
    buying_intent: Literal["low", "medium", "high"]
    has_expressed_need: bool
    is_decision_maker: Optional[bool]  # None if unclear
    confidence: float                  # 0.0 – 1.0
```

#### Configurable Parameters

| Parameter  | Default                | Environment Variable   | Description                          |
|------------|------------------------|------------------------|--------------------------------------|
| `api_key`  | `None` (auto-detect)   | `GEMINI_API_KEY`       | Google AI API key                    |
| `model`    | `gemini-2.5-flash`     | —                      | Gemini model for qualification       |

#### Qualification Criteria

- **Qualified**: Prospect demonstrates ≥2 BANT signals (need, authority, timeline, engagement)
- **Unqualified**: No genuine business need, competitor/researcher, explicit disinterest
- **Unknown**: Conversation too brief or shallow to determine

#### Failure Handling

On any error (API failure, parse error, empty response), the agent returns a
fallback result with `qualification_status="unknown"` and `confidence=0.0`.
The trace is still uploaded — it just won't match qualified/unqualified filters.

### 2. Langfuse Trace Tags

**File:** `backend/services/langfuse_service.py`

`end_conversation_trace()` now accepts an optional `tags` parameter:

```python
end_conversation_trace(
    trace=trace,
    status="completed",
    tags=["qualification:qualified"],   # NEW
)
```

Tags are set via `root_span.update_trace(tags=...)` before the span is ended.
The `propagate_attributes` context is kept open for the lifetime of the trace
to ensure the trace exists and `update_trace()` can attach tags to it.
When the trace ends, the context is closed and data is flushed to Langfuse.

### 3. Voice Agent Integration

**File:** `backend/phone/audio/pipecat_voice_agent.py`

In `_finalize_session_recording()`, after updating token usage and before
calling `end_conversation_trace()`:

1. Extracts transcript text and turn count from the conversation trace
2. Runs `LeadQualificationAgent.qualify()` if transcript has ≥ 2 turns
3. Builds tag string: `qualification:{status}`
4. Passes tags to `end_conversation_trace()`

For calls with < 2 turns or on qualification failure, defaults to
`qualification:unknown`.

### 4. Trace Fetcher (Tag Filtering)

**File:** `backend/prompt_optimizer/services/trace_fetcher.py`

Both `fetch_traces()` and `fetch_traces_with_scores()` now accept a `tags`
parameter:

```python
traces = await fetcher.fetch_traces_with_scores(
    organization_id="...",
    prompt_name="...",
    since_date=...,
    tags=["qualification:qualified"],   # Server-side filter
)
```

When `tags` is provided, it's passed to `api.trace.list(tags=...)` for
efficient server-side filtering (Langfuse returns only traces with ALL
specified tags).

### 5. Pipeline Configuration

**File:** `backend/prompt_optimizer/schemas/models.py`

`OptimizationConfig` has a new field:

```python
qualification_filter: Optional[Literal["qualified", "unqualified", "unknown"]] = Field(
    "qualified",  # Default: only analyze qualified leads
    description="Filter traces by qualification tag. Set to None to include all."
)
```

### 6. Pipeline Orchestrator

**File:** `backend/prompt_optimizer/pipeline.py`

In the `run()` method, when using the standard Langfuse trace fetch path:

```python
qualification_tags = None
if config.qualification_filter:
    qualification_tags = [f"qualification:{config.qualification_filter}"]

fetch_result = await self.trace_fetcher.fetch_traces_with_scores(
    ...,
    tags=qualification_tags,
)
```

When `source_eval_batch_id` is set (eval-batch shortcut), tags are not used
since scores come from the database.

### 7. API Endpoint

**File:** `backend/prompt_optimizer/router.py` + `api_schemas.py`

The `POST /api/prompt-optimizer/run` endpoint now accepts:

```json
{
    "organization_id": "uuid",
    "start_date": "2026-01-01T00:00:00Z",
    "end_date": "2026-02-01T00:00:00Z",
    "qualification_filter": "qualified"
}
```

| Parameter              | Type                                        | Default       | Description                                                    |
|------------------------|---------------------------------------------|---------------|----------------------------------------------------------------|
| `qualification_filter` | `"qualified" \| "unqualified" \| "unknown" \| null` | `"qualified"` | Filter traces by tag. `null` disables filtering (all traces). |

## Tag Format

Tags use a namespaced format to avoid collisions:

- `qualification:qualified`
- `qualification:unqualified`
- `qualification:unknown`

## Behaviour with Existing Traces

Existing Langfuse traces (created before this feature) will not have
qualification tags. When the pipeline filters by tag, these traces will
naturally be excluded. This is intentional — only new voice calls will have
qualification data.

To include all traces regardless of qualification, set
`qualification_filter: null` in the API request or config.

## Testing

### Unit Tests (Mocked — No API Key Needed)

```bash
cd backend
python -m pytest tests/phone/services/test_lead_qualification_agent.py -v
```

Covers:
- Schema validation (qualified, unqualified, unknown, confidence bounds)
- Mocked Gemini responses for all qualification statuses
- Edge cases: empty transcript, no client, API errors, empty response
- Tag format validation
- `end_conversation_trace()` tags integration

### Live Integration Tests (Requires GEMINI_API_KEY)

```bash
cd backend
# Load env vars first
python -m scripts.test_lead_qualification
```

Runs 4 mock conversations + edge cases against the real Gemini API to verify
end-to-end structured output parsing.

## Key Design Decisions

1. **Tag format** — Namespaced (`qualification:*`) to avoid collisions with
   future tag types (e.g., `sentiment:positive`, `region:us-west`).

2. **Failure fallback** — Always returns `qualification:unknown` on error so
   traces are never lost or untagged.

3. **Server-side filtering** — Uses Langfuse's `tags` parameter on
   `trace.list()` for efficient filtering rather than fetching all traces and
   filtering client-side.

4. **Default to qualified** — The pipeline defaults to
   `qualification_filter="qualified"` because prompt optimization should focus
   on real sales conversations, not test calls or competitors.

5. **Non-blocking for existing traces** — Old traces without tags are simply
   excluded when filtering. Set `qualification_filter=null` to include them.

6. **Lightweight agent** — Uses Gemini's structured output API with a focused
   BANT prompt, keeping latency low (~1-2 seconds) so call finalization isn't
   significantly delayed.
