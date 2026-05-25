# Recording Studio Backend Port Plan

## Goal

Port the useful backend parts of `hobbes-recording-studio` into `hobbesBackend` without copying its ad hoc app structure, database stack, or storage conventions.

The main takeaway from the exploration is:

- the experimental package is useful as a proof of interaction capture over Browserbase
- it is not yet a production-ready backend
- it is also not yet a full DOM replay pipeline

Right now the studio package does three real things:

1. creates a Browserbase session and exposes a live view URL
2. captures interaction events over CDP with injected JS
3. uploads browser-recorded `webm` video and mic audio from the frontend

It does **not** currently capture a real rrweb stream. The "structured capture" today is an action/event log plus uploaded media artifacts.

## What Is Worth Porting

These are the pieces from `hobbes-recording-studio` that are actually worth bringing over:

- Browserbase session lifecycle management
- CDP-based interaction capture
- event normalization for click/input/navigation/scroll
- the first-pass workflow generator as a starting heuristic layer

These parts should **not** be copied directly:

- its separate FastAPI app and database bootstrap
- `Base.metadata.create_all()` on startup
- wildcard CORS and unauthenticated routes
- direct storage uploads with raw service-role HTTP calls
- in-memory-only session ownership for capture/replay
- replay as a first production milestone

## What Already Exists In `hobbesBackend`

`hobbesBackend` already has the production-grade primitives the experiment is missing:

- auth and org access control
- PostgreSQL session management via `backend/db/postgres/postgres_session.py`
- repository patterns under `backend/db/repositories/`
- Supabase storage helpers in `backend/storage/service.py`
- final video asset storage via `organization_videos`
- downstream segmentation via `LocalSegmentationService`
- existing event persistence patterns in `SessionWidgetEventRepository`
- Redis/multi-worker coordination patterns already used by the phone stack

That means the right move is to port the **capability**, not the package.

## Recommended Target Architecture

Add a new bounded area in `hobbesBackend`, for example:

- `backend/demo_studio/router.py`
- `backend/demo_studio/schemas.py`
- `backend/demo_studio/services/browserbase_service.py`
- `backend/demo_studio/services/capture_service.py`
- `backend/demo_studio/services/recording_session_service.py`
- `backend/demo_studio/services/workflow_service.py`

And add new DB models/repositories for the studio-specific capture lifecycle.

### Recommended New Tables

#### `demo_recording_sessions`

Use this for the in-progress managed recording session, not for the final reusable demo asset.

Suggested fields:

- `id`
- `organization_id`
- `created_by_user_id`
- `title`
- `status`
- `browserbase_session_id`
- `browserbase_region`
- `live_view_url`
- `planned_walkthrough_json`
- `raw_recording_path`
- `raw_audio_path`
- `raw_dom_path` or `raw_dom_recording_path` when DOM capture exists
- `visible_start_ms`
- `completed_at`
- `organization_video_id`
- `error_message`
- `created_at`
- `updated_at`

#### `demo_recording_events`

Persist the action log durably with explicit ordering.

Suggested fields:

- `id`
- `demo_recording_session_id`
- `sequence`
- `event_type`
- `relative_ms`
- `page_url`
- `event_data`
- `created_at`

This should follow the same style as `session_widget_events`: sequence numbers matter more than relying on DB timestamps for ordering.

#### Optional later: `demo_recording_workflow_steps`

Do not start here unless the UI immediately needs editable steps.

The current workflow generation can initially be:

- generated on demand
- cached in JSON on `demo_recording_sessions`
- or promoted to a table later if step editing becomes real product behavior

## How This Should Connect To Existing Hobbes Models

The studio session should not be the final customer-facing asset.

The final durable output should land in existing video infrastructure:

1. a managed recording session completes
2. raw artifacts are stored
3. a final video asset is produced
4. an `organization_videos` row is created or updated
5. existing segmentation services operate on that video

This is important because `organization_videos`, `video_segmentations`, and `video_segments` already represent the reusable product-demo asset model in this repo.

So the split should be:

- `demo_recording_sessions`: capture job / studio state
- `organization_videos`: final asset for playback and segmentation

## Production Gaps In The Experimental Package

These are the main reasons not to port it wholesale.

### 1. It is not multi-worker safe

`CaptureManager` stores active CDP sockets and collected events in memory. If `create` and `stop` land on different workers, or the worker restarts, the capture state is lost.

In `hobbesBackend`, this has to be handled explicitly through:

- sticky ownership per worker
- Redis-backed ownership metadata
- or a dedicated worker/process model for capture sessions

### 2. It bypasses current auth and org scoping

The experimental routes are effectively open local-dev routes. In production these need:

- authenticated user
- organization ownership checks
- org-scoped queries and storage paths

### 3. It duplicates infra we already have

It has its own DB session layer, storage layer, model base, and app startup. All of that should be replaced with the established `hobbesBackend` patterns.

### 4. It stores the wrong final shape

The experiment persists `recording_url` and `audio_url` directly on the session row. In this repo, the long-lived end product should feed:

- `organization_videos`
- segment generation
- downstream playback/search flows

### 5. It overstates current capture capability

The experiment captures:

- click/input/navigation/scroll events
- uploaded screen recording
- uploaded mic recording

It does not currently capture:

- rrweb DOM events
- durable scene checkpoints
- page snapshots
- semantic step labels beyond heuristic generation

That affects how we should scope the first port.

## First Port Slice

This is the first slice I would actually build in `hobbesBackend`.

### Phase 1: Managed Recording Session Foundation

Build:

- authenticated studio session create/list/get/stop endpoints
- Browserbase service wrapper
- `demo_recording_sessions` model + repository
- `demo_recording_events` model + repository
- CDP capture manager ported into `demo_studio/services/capture_service.py`

Do not build yet:

- replay
- editable workflow steps
- planner/guidance
- rrweb DOM replay assumptions

### Phase 2: Artifact Ingestion And Finalization

Build:

- signed upload URLs for raw recording/audio artifacts using existing storage service
- finalize endpoint or background finalizer that attaches uploaded artifacts to the session
- optional render step that produces a final video asset
- creation/update of an `organization_videos` row

Important change from the experiment:

- prefer signed upload URLs over proxying large uploads through FastAPI

### Phase 3: Segment Proposal Layer

Build:

- port the workflow generator heuristics as a `RecordedInteractionSummarizer`
- use event boundaries plus media timing to propose candidate scenes
- convert those scenes into input for existing segmentation/video workflows

The current `workflows/generator.py` is good enough as a seed heuristic, but not yet a domain model.

## What To Defer

These should be explicitly deferred until the session foundation is stable.

### Replay

The replay engine is useful for internal QA, but it is not the first production requirement. It adds:

- another long-lived Browserbase session
- selector re-resolution problems
- more worker lifecycle complexity

Keep the generator logic; defer the replay runtime.

### Full DOM replay

Do not design the backend as if rrweb capture already exists. Add the schema with room for a DOM artifact path, but scope the first implementation around:

- action log
- raw browser recording
- raw mic audio

### Heavy background orchestration

`asyncio.create_task()` is acceptable for a prototype, but the finalization path in production should be durable enough to survive worker restarts. If the work becomes long-running, it should move to a more explicit job model.

## Concrete File Mapping

Experimental file to production destination:

- `hobbes-recording-studio/backend/bb_service/service.py`
  -> `backend/demo_studio/services/browserbase_service.py`

- `hobbes-recording-studio/backend/capture/manager.py`
  -> `backend/demo_studio/services/capture_service.py`

- `hobbes-recording-studio/backend/capture/listener.js`
  -> `backend/demo_studio/assets/listener.js`

- `hobbes-recording-studio/backend/capture/same_tab.js`
  -> `backend/demo_studio/assets/same_tab.js`

- `hobbes-recording-studio/backend/workflows/generator.py`
  -> `backend/demo_studio/services/workflow_service.py`

- `hobbes-recording-studio/backend/sessions/router.py`
  -> split across `router.py`, `recording_session_service.py`, storage integration, and auth deps

## Recommended Implementation Order

1. Add schema and migrations for `demo_recording_sessions` and `demo_recording_events`.
2. Add SQLAlchemy models and repositories following current repo conventions.
3. Add auth/org-scoped session APIs.
4. Port Browserbase session creation and CDP capture logic.
5. Replace direct file upload endpoints with signed-upload flow using existing storage service.
6. On completion, create/update an `organization_videos` record so the output enters the existing segmentation pipeline.
7. Only then evaluate whether workflow-step persistence or replay is still needed.

## Bottom Line

The first production port should be:

- Browserbase session management
- structured event capture
- studio session persistence
- artifact ingestion into existing Hobbes video infrastructure

The first production port should **not** be:

- a copy of the experimental app
- a replay engine
- a full new video asset model
- a DOM replay system that the experiment does not yet actually implement
