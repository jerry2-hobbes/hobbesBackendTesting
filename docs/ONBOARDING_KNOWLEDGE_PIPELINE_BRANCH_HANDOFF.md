# Onboarding Knowledge Pipeline Branch Handoff

## Purpose

This document is a comprehensive handoff for the `knowledge_docs_interview` branch.

It explains:

- what problem this branch solves
- how the onboarding/training pipeline worked before
- how it works now
- what changed in the backend logic and data model
- how public interviewer links now fit into the product
- how prompt updates now relate to knowledge changes
- how existing customers and older interviewer links are handled
- what remains intentionally out of scope or still imperfect

This branch materially changes onboarding from a "latest interview session wins" model into a persistent training workspace with canonical knowledge, ingestion history, and safer prompt updates.

## Executive Summary

The system now treats onboarding/training as a long-lived knowledge workflow instead of a set of isolated interview sessions.

The key product shifts are:

- there is now a canonical upstream knowledge profile for a training workspace
- uploaded docs, videos, URLs, interview sessions, and manual resolutions all merge into that canonical profile
- semantic interpretation now uses structured LLM proposals where appropriate, while state mutation remains deterministic in backend code
- prompt/config refreshes are now driven by canonical knowledge changes instead of raw uploads or latest-session state
- organizations now default to one primary training workspace instead of creating parallel interviewer records by default
- older interviewer records can be explicitly consolidated into the primary workspace
- training creation, attach, reingest, and consolidation now run in the background
- normal attach/update operations are now delta-aware, while explicit reingest remains the full rebuild path

## The Core Product Problem We Were Solving

Before this branch, the onboarding system had a structural weakness:

- document extraction existed
- interview sessions existed
- generated summaries existed
- but there was no durable, canonical resolved source of truth that accumulated across time

In practice that meant:

- a new interview session did not reliably push its knowledge upstream
- multiple sessions under the same interviewer could drift
- downstream consumers often behaved like "latest session wins"
- new docs could improve extraction, but the system did not have a clear canonical layer to decide whether prompt changes were needed

That was incompatible with the product direction:

- one agent per org
- one long-lived training workspace
- docs and interviews continuously improving the same knowledge base
- prompt updates derived safely from that accumulated knowledge

## The New Mental Model

The clean model after this branch is:

1. raw source evidence
2. ingestion event
3. canonical resolved knowledge
4. derived prompt/config output

In concrete terms:

- raw evidence lives in org knowledge assets
- each upload/attach/reingest becomes an ingestion batch
- the resolved state lives in the canonical interviewer knowledge profile
- prompt/config generation is a downstream derivative of that canonical profile

This is the most important conceptual change in the branch.

## How The Data Model Works Now

### 1. Raw Source Evidence

Raw per-source evidence still lives at the organization level in:

- `organization_knowledge_assets`

This is the source of truth for:

- what each uploaded file said
- what each URL extraction produced
- what each video asset produced

This layer is reusable across the org and not tied to a single interview session.

### 2. Ingestion Events

Each training update is tracked in:

- `onboarding_interviewer_ingestion_batches`

This represents a single ingestion event, such as:

- initial upload
- attach knowledge
- reingest
- manual open-question resolution
- consolidation

Each batch records provenance such as:

- which asset IDs were included
- the base canonical profile version
- the merged canonical profile version
- prompt impact details
- draft open questions and conflicts

### 3. Canonical Resolved Knowledge

The canonical resolved knowledge layer lives in:

- `onboarding_interviewer_knowledge_profiles`

This is now the interviewer-level source of truth for:

- confirmed topic knowledge
- open questions
- confidence by area
- source map / provenance
- current canonical version

This profile is what future interview planning and prompt-impact logic should rely on.

### 4. Training Workspace Container

The durable training workspace itself is still:

- `onboarding_interviewers`

But its role is different now.

It is no longer just a shareable interview link record. It now acts as the container for:

- the public interviewer token/link
- the current extracted/synthesized snapshot
- the current shared interview rubric
- the relationship to the canonical knowledge profile
- the prompt freshness state
- the active primary training workspace for the org

### 5. Sessions Are No Longer The Source Of Truth

Interview sessions still live in:

- `onboarding_interviewer_sessions`
- `onboarding_interviewer_entries`

But they are now treated as:

- evidence
- human confirmation
- merge input
- audit trail

They are not the final resolved truth anymore.

## The Most Important Behavioral Changes

## Canonical Knowledge Now Flows Upstream

Completed interview sessions now merge back into the canonical interviewer profile.

That means:

- session-local knowledge is no longer stranded
- future sessions inherit prior confirmed understanding
- downstream generation can read canonical knowledge instead of only reading the newest transcript

This is the core architecture fix.

## Open Questions Are First-Class

Open questions now live on the canonical profile and represent unresolved gaps/conflicts.

They can be answered through:

- new uploaded docs/videos/assets
- follow-up interviews
- in-platform admin resolution

They also now influence future interview planning, so the system does not incorrectly skip a topic just because its confidence is high if it still has unresolved gaps.

## Semantic Interpretation Is Hybrid, Not Heuristic

One of the later improvements on the branch was moving away from brittle keyword routing in the onboarding knowledge flow.

The system now follows a hybrid pattern:

- LLMs are used to interpret messy human language, propose canonical topic/domain matches, and propose structured knowledge patches
- backend code still deterministically validates and applies those proposals to canonical state

This means:

- session merges can use LLM-proposed structured canonical patches
- admin open-question resolution can semantically match answers to existing gaps
- prompt-impact and versioning logic still remain deterministic and auditable

Just as important, the branch removes most of the old keyword/regex-style semantic routing that tried to infer topics from raw text with hand-built heuristics.

The system still has a fixed topic ontology, but it no longer tries to guess meaning from string matching in the core onboarding knowledge flow.

## Prompt Impact Is Explicit

The system now computes whether new canonical knowledge should affect prompt/config generation.

This includes:

- which knowledge domains changed
- whether those changes are prompt-relevant
- whether prompt regeneration is recommended or required
- which profile version the prompt was last aligned with

This is tracked on:

- `onboarding_interviewers.prompt_status`
- `onboarding_interviewers.last_prompt_profile_version`
- `onboarding_interviewers.prompt_impact_summary`
- batch-level `prompt_impact`

## Prompt Refreshes Are Scoped And Safe

Onboarding-driven prompt refreshes no longer overwrite the entire prompt/config blindly.

The branch aligns onboarding refresh behavior with the same section-policy model used by the prompt optimizer:

- only editable company and hybrid sections are updated
- locked sections are preserved
- non-prompt agent edits do not create new prompt versions
- doc-driven refreshes only patch fields implicated by the canonical prompt-impact diff

This was a major safety improvement.

## One Primary Training Workspace Per Org

This branch intentionally moves the product toward:

- one org
- one agent
- one primary training workspace
- many updates over time

Instead of:

- many disconnected training/interviewer records being created by default

Now:

- new create-training actions reuse the org's primary workspace if one already exists
- the primary workspace accumulates knowledge over time
- older interviewer records remain preserved as legacy history

## Legacy Interviewers Can Be Consolidated Explicitly

For orgs that already had multiple interviewer links/training records, we do not silently auto-merge them.

Instead, the branch adds an explicit consolidation flow that:

- picks a target primary workspace
- attaches/reuses missing sources
- replays completed historical sessions into the primary canonical profile
- archives the superseded legacy interviewer rows

This is safer than automatic destructive merging.

## End-To-End Pipeline: How It Works Now

## A. Initial Training Creation

When an admin creates training:

1. the system checks whether the org already has a primary training workspace
2. if not, it creates one
3. the create call returns quickly with the workspace in `processing`
4. background processing extracts sources, synthesizes knowledge, builds the rubric, and seeds the canonical profile
5. the frontend polls until the workspace is ready

If the org already has a primary workspace:

- the same create action behaves like an attach/update into the existing primary workspace

## B. Attaching New Knowledge

When new docs/videos/assets are attached to an existing training workspace:

1. the workspace is marked `processing`
2. the endpoint returns quickly
3. a background job processes the update
4. a new ingestion batch is created
5. canonical knowledge is refreshed upstream
6. prompt impact is recomputed

Important behavior:

- normal attach is now delta-aware
- unchanged website and knowledge-base sources are reused from cached extraction
- only new assets/uploads are processed on normal attach
- if selected video set changes, the combined video overview is recomputed
- explicit reingest remains the full rebuild path

## C. Reingest

Reingest is the admin recovery/rebuild tool.

Supported modes:

- `refresh_sources`
- `rebuild_profile`
- `full_rebuild`

Conceptually:

- `refresh_sources` reruns the source extraction/synthesis layer
- `rebuild_profile` reconstructs canonical knowledge from current interviewer snapshot plus historical sessions
- `full_rebuild` does both

This is the main migration/recovery path for older workspaces.

## D. Public Interview Sessions

The public interviewer link still exists and still matters, but it now sits on top of a persistent training workspace.

Behavior:

- a single training workspace can have many interview sessions over time
- new sessions start from the latest interviewer rubric
- the rubric is now informed by canonical confidence and open questions
- completed sessions merge back into canonical knowledge

Important nuance:

- if a user resumes an already in-progress session, they resume that existing session
- they do not mid-flight switch to a newly rebuilt rubric
- new knowledge influences the next new session, not the currently resumed one

That is the correct product behavior.

## E. In-Platform Open Question Resolution

Admins can now resolve open questions directly in the platform.

That flow:

1. reads the current open questions from the canonical profile
2. allows admin-provided answers
3. merges those answers into canonical confirmed summaries
4. removes the resolved open questions
5. creates a manual-resolution ingestion batch
6. recomputes prompt impact

This means not every unresolved gap requires another external/public interview.

The important nuance now is that this flow is hybrid:

- the LLM can help interpret whether an admin answer semantically resolves an existing open question
- backend code still decides what gets written, what question gets removed, what version increments, and what prompt impact is recorded

## How Interview Planning Works Now

Interview planning is more delta-aware than before.

The rubric/planner now combines:

- current extracted facets
- current synthesis
- canonical confidence
- canonical open questions
- synthesis conflicts and unknowns

This enables three important behaviors:

- settled/high-confidence topics can be skipped
- unresolved questions can force a topic back into the rubric
- new docs can cause follow-up questioning in the right domains

This avoids the old failure mode where the system "knew" there were unresolved gaps but generated an empty rubric anyway.

Another important detail is that follow-up topic inclusion now depends on explicit structured topic information from synthesis/canonical state, not brittle keyword routing over question text.

## How Prompt Updates Work Now

The intended chain is now:

1. source changes
2. canonical knowledge changes
3. canonical diff is computed
4. prompt impact is assessed
5. prompt freshness state is updated
6. generation/apply uses canonical profile versioning

This means prompt updates are now tied to:

- meaningful resolved knowledge changes

instead of:

- raw upload events
- latest interview transcript
- unrelated config edits

### Prompt Safety Rules

The branch now enforces:

- doc-driven refreshes only touch company or hybrid editable sections
- locked sections remain untouched
- unrelated agent settings do not create prompt versions
- prompt refresh logic follows the same editable-section policy model used by the prompt optimizer

That makes onboarding-driven prompt updates much safer for production.

## How Existing Customers And Legacy Data Are Handled

This branch is backward compatible in the following sense:

- old interviewer records still load
- old public interview links still work
- historical sessions are preserved
- existing org knowledge assets remain valid

But old interviewers do not auto-magically become one merged record on deploy.

Instead:

- one primary training workspace is selected per org
- future updates flow into that primary workspace
- older interviewer records remain as legacy history
- admins can explicitly run reingest or consolidation to pull old knowledge forward

This is the safer migration approach.

## Background Processing Changes

Before this branch:

- create training blocked inline
- attach knowledge blocked inline
- reingest blocked inline
- consolidation blocked inline

Now:

- those flows return quickly
- the workspace is marked `processing`
- the heavy work runs in a background task with a fresh DB session
- the frontend is expected to poll training status

This is a major UX and product readiness improvement.

## Delta Ingestion Changes

One of the last major improvements on the branch was making normal attach/update operations more efficient.

The previous attach behavior effectively recomputed from the full effective source set every time.

Now the normal attach path:

- reuses cached website extraction when the website URL did not change
- reuses cached knowledge-base extraction when the KB URL did not change
- only processes newly added assets and uploads on normal attach
- recomputes combined demo-video overview when selected videos change
- reserves full source refreshes for explicit reingest

This makes the default "add a new doc" workflow much more scalable.

## What Changed In The Product Interpretation Of "Interviewer"

Historically, the interviewer object mostly behaved like:

- a shareable public interview link

After this branch, the interviewer object should be thought of more as:

- the primary training workspace for the org

The public link still exists, but it is now just one interaction surface into the broader training system.

That is an important framing shift.

## Platform / Frontend Implications

There is companion platform work associated with this backend direction.

The platform now supports:

- primary training workspace centric UX
- attach knowledge
- reingest
- consolidate legacy training
- open-question review
- canonical knowledge visibility
- prompt/training update visibility

The training page should increasingly be thought of as:

- the operational control surface for the training workspace

not:

- the full org knowledge browser

This distinction matters because canonical knowledge history and source library concerns are broader than a single training session page.

## Important Commit Themes On This Branch

The branch evolved through a few major themes:

### Canonical Knowledge Foundation

- canonical profile table/model
- ingestion batch model
- merge sessions upstream

### Prompt Freshness And Safe Prompt Updates

- prompt impact tracking
- scoped prompt application
- avoiding prompt version churn for non-prompt edits

### Primary Training Workspace Model

- one primary training workspace per org
- explicit legacy consolidation

### Operational Flows

- attach knowledge
- reingest
- in-platform open question resolution
- background processing
- delta attach optimization

### Safety And Correctness

- concurrent canonical profile merge protection
- better unresolved-gap planning behavior
- durable file-backed reingestability
- hybrid LLM interpretation with deterministic profile updates
- removal of brittle keyword/topic routing from the onboarding knowledge flow

## What Is Better Now

The system is materially better in these ways:

- knowledge now has a true upstream canonical layer
- interview sessions accumulate instead of fragmenting
- prompt updates are driven from resolved knowledge instead of ad hoc signals
- semantic knowledge interpretation is smarter without handing full state control to the model
- the product model aligns with one primary training workspace per org
- old interviewer sprawl can be cleaned up explicitly
- users no longer wait for long source-processing operations inline
- normal doc attach is no longer forced to do a full rebuild

## What Is Still Intentionally Not Perfect

This branch significantly improves the architecture, but a few things are still natural follow-up work rather than already-finished end state:

### 1. Full Org-Level Knowledge View

The training workspace now has the right internal model, but a fuller org-level knowledge browser would still be useful for:

- source inventory
- canonical knowledge browsing
- full ingestion timeline across time

### 2. Even Smarter Delta Processing

The attach flow is now substantially better, but there is still room to get more sophisticated about:

- source-level invalidation
- more granular video aggregation strategies
- more targeted re-synthesis

### 3. Background Job Infrastructure

The branch uses in-process async background tasks, which is consistent with existing project patterns.

Longer term, a more durable queue/worker model could still be valuable if these jobs become more mission-critical or resource-intensive.

### 4. Terminology Cleanup

The data model still uses the term `interviewer`, but product-wise the object is now much closer to:

- training workspace
- training profile
- onboarding knowledge workspace

The current terminology works, but it may eventually be worth aligning naming with the product model.

## Recommended Way To Explain This To Non-Engineers

The simplest explanation is:

"We changed onboarding from a one-off interview flow into a persistent training system. Now every uploaded doc, video, and interview improves one canonical training profile for the agent over time. The system can track what changed, decide whether the prompt needs to be updated, and keep older history without losing it."

That is the core product story.

## Recommended Manual Test Cases

For product confidence, the highest-signal tests are:

1. create a new training workspace from URLs/files/assets
2. verify it becomes ready asynchronously
3. complete a public interview and confirm canonical summaries update
4. attach a new pricing or discovery doc and confirm the workspace processes in background
5. verify the next new interview asks about newly introduced gaps instead of re-asking settled topics
6. resolve open questions in-platform and confirm canonical knowledge updates
7. reingest an older workspace and confirm old knowledge is pulled upstream
8. consolidate legacy training workspaces into the primary one and confirm history is preserved while legacy rows are archived

## Bottom Line

This branch changes onboarding from a fragile, session-centric flow into a persistent knowledge and training system.

That is the main result.

The system now has:

- one canonical knowledge source per training workspace
- explicit ingestion history
- safer prompt update logic
- primary-workspace semantics
- legacy migration/consolidation paths
- asynchronous operational flows
- delta-aware knowledge updates

This is much closer to the product vision of a single agent whose training improves continuously over time as new materials are added.
