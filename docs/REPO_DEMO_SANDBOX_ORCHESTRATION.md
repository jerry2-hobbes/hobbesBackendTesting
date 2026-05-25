# Repo Demo Sandbox Orchestration Contract

This document defines the product and engineering contract for turning a
customer GitHub repo into a verified, customer-facing interactive Daytona demo.
It is the shared boundary between:

- Hobbes backend repo connection, recipe persistence, and launch APIs.
- Code indexing and codebase-agent analysis.
- Agent sandbox execution and startup verification.
- Daytona demo sandbox launch, preview, browser control, and teardown.
- Frontend UI phases for onboarding and operator review.

The goal is not just "launch a sandbox." The goal is a repeatable system where
an agent can inspect a repo, learn how to run it, verify that in isolation, save
the verified launch recipe, and later create safe demo sandboxes for end users.

## Current Code Anchors

Backend:

- `backend/daytona_demo/router.py`
  - Repo install/status/list endpoints.
  - Repo demo recipe draft/index/candidate/verify/promote/launch endpoints.
  - Current metadata keys: `code_indexing`, `recipe_generation`,
    `recipe_candidate`, `sandbox_verification`.
- `backend/daytona_demo/repo_demo.py`
  - Converts a recipe candidate config into the Daytona launch contract.
- `backend/daytona_demo/service.py`
  - Low-level Daytona sandbox create, setup, service start, preview, logs, stop,
    and delete operations.
- `backend/db/models/daytona_demo_recipe.py`
  - Mutable customer repo demo recipe record.
- `backend/db/models/customer_demo_recipe.py`
  - Generic draft/version persistence for customer demo recipes.

Codebase-agent:

- Indexes repos and owns code intelligence.
- Generates recipe candidates from completed indexes.
- Owns startup plan analysis, sandbox command execution, and verification loops.
- Should own the repair loop for failed candidate verification.

## Sandbox Types

### Agent Sandbox

Internal, non-customer-facing sandbox used by the agent to learn and verify.

Responsibilities:

- Clone one or more customer repos.
- Install dependencies and run setup commands.
- Run tests, start commands, and probes.
- Capture command history, logs, env requirements, open ports, failures, and
  fixes.
- Produce or revise a recipe candidate.

Rules:

- Can access private repo credentials only through short-lived scoped auth.
- Can write inside its workspace.
- Must not expose a public customer-facing preview by default.
- May run destructive commands only within its isolated workspace.
- Must persist all commands and failure evidence needed for review.

### Verification Sandbox

Internal sandbox launched from a recipe candidate to prove that the candidate
works before promotion.

Responsibilities:

- Use the exact candidate config, setup steps, env template, service commands,
  and expected ports.
- Start the app and create preview URLs.
- Run objective checks against the preview and service health.
- Return a structured pass/fail bundle.

Rules:

- It is disposable.
- It is evidence for promotion, not the durable customer demo environment.
- It should be kept only when debugging is explicitly enabled.

### Demo Sandbox

Customer-facing sandbox launched from a promoted verified recipe.

Responsibilities:

- Start fast and reliably for a visitor/operator.
- Use dummy or tenant-approved demo data.
- Disable or stub dangerous actions.
- Expose signed preview URLs to the widget.
- Emit logs and lifecycle events for support/debugging.
- Expire and clean up predictably.

Rules:

- Must not receive broad repo credentials.
- Must not expose source code, secrets, or internal agent logs to visitors.
- Must have a TTL, max runtime, and cleanup path.
- Should launch from a prepared snapshot when the recipe is stable enough.

## State Machine

The high-level orchestration path is:

```text
repo_connected
  -> recipe_draft_created
  -> indexing_submitted
  -> indexing_running
  -> index_complete
  -> candidate_generated
  -> verification_running
  -> candidate_verified
  -> candidate_promoted
  -> demo_launching
  -> demo_live
  -> demo_ended
```

Failure and repair paths:

```text
indexing_failed
  -> indexing_retry_requested

candidate_generation_failed
  -> candidate_generation_retry_requested

verification_failed
  -> candidate_repair_requested
  -> candidate_repaired
  -> verification_running

demo_launch_failed
  -> launch_retry_requested

demo_expired
  -> demo_ended
```

Current backend state is split across `daytona_demo_recipes.status` and
`metadata_json`. For now:

- `daytona_demo_recipes.status` remains the coarse persisted recipe state:
  `draft`, `verifying`, `verified`, `failed`, and later `active`/`archived`.
- `metadata_json.recipe_generation.status` is the UI/operator phase.
- `metadata_json.sandbox_verification.status` is the verification result.
- Future work should add a single `metadata_json.orchestration` object so the UI
  and workers do not need to infer state from multiple nested keys.

## Required Artifacts

Each stage must persist enough information for retry, review, and debugging.

### Repo Connection Artifact

Minimum fields:

- `provider`: `github`
- `installation_id`
- `repository_id`
- `repo_url`
- `repo_full_name`
- `default_branch`
- `selected_branch`
- `root_dir`
- `permissions_snapshot`

### Indexing Artifact

Current location: `metadata_json.code_indexing`.

Minimum fields:

- `job_id`
- `status`
- `repo_index_id`
- `submitted_at`
- `completed_at`
- `trigger`
- `target_ref`
- `commit_sha`
- `error`

### Recipe Candidate Artifact

Current location: `metadata_json.recipe_candidate`.

Minimum fields:

- `id`
- `recipe_id`
- `repo_index_id`
- `repo_url`
- `branch`
- `commit_sha`
- `source`: model, deterministic fallback, human edit, repair loop, etc.
- `model`
- `confidence`
- `candidate.config`
- `candidate.env_template`
- `candidate.demo`
- `candidate.package_manager`
- `candidate.evidence`
- `evidence_summary`
- `usage`

Candidate config must be sufficient to build a Daytona launch plan:

```json
{
  "services": {
    "frontend": {
      "command": "npm run dev -- --host 0.0.0.0",
      "cwd": ".",
      "port": 5173,
      "readinessTimeoutSeconds": 180,
      "preview": true,
      "primary": true
    }
  },
  "env": {},
  "database": null,
  "demo": {}
}
```

### Sandbox Run Artifact

This is the missing durable abstraction. Today verification stores a compact
result in `metadata_json.sandbox_verification`; we should make this a first
class artifact before the repair loop grows.

Minimum fields:

- `id`
- `type`: `agent`, `verification`, or `demo`
- `status`: `queued`, `creating`, `running`, `passed`, `failed`, `stopped`,
  `expired`, `deleted`
- `recipe_id`
- `candidate_id`
- `repo_index_id`
- `sandbox_id`
- `daytona_region`
- `created_at`
- `started_at`
- `completed_at`
- `expires_at`
- `preview_urls`
- `setup_steps`
- `services`
- `env_var_keys`
- `command_history_ref`
- `logs_ref`
- `failure_bundle`
- `created_by`: `agent`, `operator`, `visitor`

### Verification Result Artifact

Current location: `metadata_json.sandbox_verification`.

Minimum fields:

- `status`: `passed` or `failed`
- `candidate_id`
- `sandbox_run_id`
- `sandbox_id`
- `preview_url`
- `launch_plan`
- `checks`
- `elapsed_seconds`
- `failure_bundle`

Example checks:

```json
[
  {
    "name": "service_started",
    "status": "passed",
    "service": "frontend",
    "port": 5173
  },
  {
    "name": "preview_http_200",
    "status": "passed",
    "url": "https://..."
  },
  {
    "name": "browser_smoke",
    "status": "passed",
    "selector_or_text": "Dashboard"
  }
]
```

### Failure Bundle

Failure bundles are the input to the repair loop.

Minimum fields:

- `phase`: clone, install, setup, start, readiness, browser_smoke, policy
- `failed_command`
- `exit_code`
- `stdout_tail`
- `stderr_tail`
- `service_name`
- `cwd`
- `port`
- `preview_url`
- `logs_ref`
- `suspected_causes`
- `repair_hints`
- `safe_to_retry`

The repair loop should consume this bundle plus the previous candidate and
produce a new candidate revision.

## Security Boundaries

Agent and verification sandboxes:

- May receive repo clone credentials.
- May receive temporary service credentials needed for private package install.
- Must not pass visitor-provided input to shell commands.
- Must persist redacted command output.

Demo sandboxes:

- Should not receive repo clone credentials.
- Should not include real production API keys.
- Should use demo or stubbed services.
- Should block or no-op dangerous actions such as export, send, delete, launch,
  charge, invite, or external webhook execution unless a customer explicitly
  approves the action for demo mode.
- Should expose only signed preview/browser endpoints.

Backend:

- Owns organization access control.
- Owns launch authorization.
- Owns promotion gating.
- Owns cleanup and TTL enforcement.

Codebase-agent:

- Owns repo understanding and recipe candidate generation.
- Owns command execution for agent exploration.
- Owns candidate repair recommendations.
- Must return evidence, not just prose.

## Launch Policies To Decide

These are product/infra choices that should be explicit per customer or recipe.

- Demo sandbox creation:
  - `cold`: clone/install/start on every launch.
  - `prepared_snapshot`: launch from a prepared Daytona snapshot.
  - `warm_pool`: keep N ready demo sandboxes for high-traffic pages.
- TTL:
  - Visitor sandbox TTL.
  - Operator verification sandbox TTL.
  - Failed sandbox retention window.
- Concurrency:
  - Max live demo sandboxes per organization.
  - Max concurrent agent verification sandboxes per organization.
  - Queue priority when multiple customers are onboarding.
- Credential policy:
  - GitHub App installation token only during agent/verification.
  - No clone credentials in customer-facing demo launch when using snapshots.
- Preview policy:
  - Public signed preview allowed for widget.
  - Internal previews only for verification unless explicitly exposed.

## Promotion Gate

A candidate can be promoted only when:

- The indexed repo commit matches the candidate commit or an accepted branch ref.
- Required config fields are present: services, command, cwd, port.
- Verification sandbox launched from the candidate.
- At least one primary preview was created.
- Service readiness checks passed.
- Browser smoke check passed or was explicitly waived by an operator.
- No policy check failed.
- Failure bundle is empty or marked waived with an operator reason.

Promotion writes:

- `recipe.config_json`
- `recipe.env_template_json`
- `recipe.demo_json`
- `recipe.status = verified`
- `recipe.verified_commit_sha`
- `recipe.verified_branch`
- `recipe.last_sandbox_id`
- `recipe.last_preview_url`
- `recipe.last_launch_metadata_json`

## First Implementation Slices

### Slice 1: First-class sandbox run records

Add a durable `daytona_sandbox_runs` table or equivalent repository abstraction.
This should capture verification/demo runs independent of recipe metadata.

Status in this branch:

- Added `daytona_sandbox_runs` model, repository, Supabase migration, and response schema.
- Candidate verification now creates a `verification` run and records pass/fail state, sandbox id, preview URLs, sanitized launch plan, checks, and failure bundle.
- Added `GET /api/daytona/sandboxes/repo-demo/sandbox-runs/{run_id}` for polling a run by organization.

Why first:

- The repair loop needs a durable command/log/failure bundle.
- Operators need to inspect what happened without digging through nested JSON.
- Demo launch observability needs the same structure as verification.

### Slice 2: Async verification job

Move candidate verification from a synchronous HTTP request into a queued job:

```text
POST /recipe-candidate/verify
  -> creates sandbox_run(type=verification, status=queued)
  -> returns 202
  -> worker launches Daytona sandbox
  -> worker records checks/failure bundle
  -> recipe metadata updates to passed/failed
```

Status in this branch:

- `POST /recipe-candidate/verify` now defaults to async verification.
- The endpoint creates a `daytona_sandbox_runs` row with `status=queued`,
  writes queued verification metadata onto the recipe, returns `202`, and
  schedules the Daytona launch outside the request path.
- The async executor updates the run and recipe metadata to `running`,
  `passed`, or `failed`.
- Current implementation uses an in-process async task. The durable run
  contract is intentionally shaped so this can move behind a real worker
  without changing the UI polling object.

Why second:

- Verification can take minutes.
- Repair loops will need multiple attempts.
- The UI can poll one durable status object.

### Slice 3: Repair loop contract

When verification fails:

```text
failure_bundle + previous_candidate + repo_index_id
  -> codebase-agent repair endpoint
  -> new candidate revision
  -> new verification sandbox run
```

The backend should store each attempt and only promote a passed candidate.

### Slice 4: Demo launch policy

Separate verification launch from user-facing launch:

- Verification sandbox proves correctness.
- Demo sandbox is created from the promoted recipe.
- Stable recipes should move toward prepared snapshots or warm pools.

### Slice 5: Policy checks and browser smoke

Add objective checks before promotion:

- HTTP readiness.
- Browser page load.
- Forbidden network/action checks where possible.
- Required route smoke tests from the recipe demo metadata.

## Near-term Build Order

1. Add `daytona_sandbox_runs` persistence and response schemas.
2. Wire candidate verification to create/update a sandbox run.
3. Keep the current synchronous verify behavior, but write the run artifact.
4. Add a poll endpoint for sandbox run status.
5. Move verification execution to a worker.
6. Add repair-loop endpoint in codebase-agent and call it after failed runs.
7. Add demo sandbox launch records and TTL cleanup.
