# Repo Demo Local E2E Testing

This guide explains how to test the repo-demo pipeline locally while the system
is split across Hobbes Backend, hobbesCodebaseAgent, Daytona, and the frontend
operator UI.

Hobbes Backend is the control plane for the product flow: GitHub installation
state, repo-demo drafts, verification sandboxes, repair orchestration, and
candidate promotion. hobbesCodebaseAgent owns repo indexing, recipe candidate
generation, and agentic repair.

The current flow is:

```text
repo draft -> indexing job -> completed index -> recipe candidate
  -> Daytona verification sandbox
  -> if failed: repair bundle -> codebase-agent repair sandbox -> repaired candidate
  -> re-verify -> promotion
```

There is not yet one perfect one-click E2E script because the full flow depends
on org auth, GitHub App installation state, Daytona credentials, and frontend
operator state. The sections below give the useful local test layers.

For codebase-agent-only Daytona checks, see
`docs/daytona-e2e-workflows.md` in the `hobbesCodebaseAgent` repo.

## 1. Start hobbesCodebaseAgent Locally

Run this from `hobbesCodebaseAgent`.

Set `.env`:

```sh
OPENAI_API_KEY=...

# Required for private repo clone/index/repair when using the GitHub App path.
GITHUB_APP_ID=...
GITHUB_APP_PRIVATE_KEY_BASE64=...
GITHUB_APP_SLUG=...

# Required for live Daytona repair validation.
DAYTONA_API_KEY=...
SANDBOX_RUNNER_PROVIDER=daytona
RECIPE_REPAIR_ENABLE_SANDBOX_AGENT=true
RECIPE_REPAIR_SANDBOX_PROVIDER=daytona
RECIPE_REPAIR_AGENT_MAX_TURNS=24
```

Start the local code-indexing stack:

```sh
docker compose up -d --build postgres fastapi index-worker
```

The API should be available at `http://localhost:8001`.

Useful logs:

```sh
docker compose logs -f fastapi index-worker
```

## 2. Smoke Test Indexing And Candidate Generation

Run this from `hobbesCodebaseAgent`.

This validates:

- repo-index job creation
- worker claim/process flow
- clone/index/chunk/embed persistence
- recipe candidate generation from a completed index

Submit a public repo first:

```sh
BASE=http://localhost:8001
REPO=https://github.com/sindresorhus/p-map.git

JOB_ID=$(curl -s -X POST "$BASE/repo-index-jobs" \
  -H "Content-Type: application/json" \
  -d "{\"repo_url\":\"$REPO\",\"trigger\":\"manual\",\"target_ref\":\"HEAD\",\"requested_by\":\"local-dev\"}" \
  | jq -r '.id')

echo "JOB_ID=$JOB_ID"
```

Poll until `status` is `complete`:

```sh
watch -n 2 "curl -s $BASE/repo-index-jobs/$JOB_ID | jq '{status, repo_index_id, error_code, error_message, metrics}'"
```

Generate a recipe candidate from the completed index:

```sh
INDEX_ID=$(curl -s "$BASE/repo-index-jobs/$JOB_ID" | jq -r '.repo_index_id')

curl -s -X POST "$BASE/repo-indexes/$INDEX_ID/recipe-candidate" \
  -H "Content-Type: application/json" \
  -d '{"metadata":{"source":"local-dev-smoke"}}' \
  | jq
```

Expected result:

- job status becomes `complete`
- `repo_index_id` is present
- candidate response includes `candidate.config.services`
- candidate response includes `evidence_summary`

If `evidence_summary.code_chunk_count` is `0`, indexing may still have
completed, but candidate evidence selection likely needs improvement for that
repo shape.

## 3. Start Hobbes Backend Locally

Start Hobbes Backend the normal local way. From this repo:

```sh
cd backend
docker compose up --build
```

Set the code-indexing and repair env vars in the backend `.env`.

If Hobbes Backend runs directly on the host, use:

```sh
CODE_INDEXING_API_BASE_URL=http://localhost:8001
CODEBASE_AGENT_API_BASE_URL=http://localhost:8001
```

If Hobbes Backend runs in Docker Desktop and hobbesCodebaseAgent is published on
the host, use:

```sh
CODE_INDEXING_API_BASE_URL=http://host.docker.internal:8001
CODEBASE_AGENT_API_BASE_URL=http://host.docker.internal:8001
```

Also set:

```sh
CODE_INDEXING_API_KEY=
CODE_INDEXING_API_TIMEOUT_SECONDS=15
CODE_INDEXING_API_RECIPE_CANDIDATE_TIMEOUT_SECONDS=180

CODEBASE_AGENT_API_KEY=
CODEBASE_AGENT_REPAIR_TIMEOUT_SECONDS=300
CODEBASE_AGENT_RECIPE_REPAIR_PATH=/recipe-candidates/repair

DAYTONA_API_KEY=...

GITHUB_APP_ID=...
GITHUB_APP_PRIVATE_KEY_BASE64=...
GITHUB_APP_SLUG=...
GITHUB_APP_INSTALL_URL=...
```

Local hobbesCodebaseAgent `main.py` is not API-key protected, so the local
`CODE_INDEXING_API_KEY` and `CODEBASE_AGENT_API_KEY` values can be blank. A
deployed code-indexing API may require the configured API-key header.

Useful backend logs:

```sh
docker logs -f backend-fastapi-1
```

## 4. Test The Full Product Flow Through The UI

This is the closest test to actual product behavior.

Use the frontend operator UI:

1. Install or confirm the GitHub App.
2. Select a repo.
3. Create a repo-demo draft.
4. Trigger indexing.
5. Wait for index complete.
6. Generate a recipe candidate.
7. Verify the candidate.
8. Poll the sandbox run and inspect preview URL, logs, warnings, env keys, and evidence.
9. If verification fails, generate a repaired candidate.
10. Review the repaired candidate diff and record an approval/rejection decision.
11. Re-verify the approved repaired candidate.
12. Promote the candidate if verification passes.

Backend endpoints involved:

```text
POST /api/daytona/sandboxes/repo-demo/github/recipes/draft
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/index
GET  /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate/verify
GET  /api/daytona/sandboxes/repo-demo/sandbox-runs/{run_id}
GET  /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate/repair-bundle
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate/repair
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate/review
POST /api/daytona/sandboxes/repo-demo/recipes/{recipe_id}/recipe-candidate/promote
```

Expected result:

- draft recipe is created
- indexing job is submitted and completed by the code-indexing worker
- recipe candidate is generated from the completed index
- verification returns `202` with a sandbox run id
- sandbox run transitions through `queued` or `running` to `passed` or `failed`
- passed runs include a Daytona sandbox id and preview URL
- failed runs include a repair bundle
- repair calls hobbesCodebaseAgent and returns `repaired`, `blocked`, or `no_change`
- repaired candidates reset verification state and must be verified again
- repaired candidates include `metadata.candidate_review` with a command/env diff and pending review state
- review decisions are appended to `metadata.candidate_reviews`
- promotion is allowed only after successful candidate verification

## 5. Test Repair From Backend Without UI

Use this after a candidate verification run has failed.

```sh
BACKEND=http://localhost:8000
ORG_ID=...
RECIPE_ID=...
SANDBOX_RUN_ID=...
CANDIDATE_ID=...

curl -s "$BACKEND/api/daytona/sandboxes/repo-demo/recipes/$RECIPE_ID/recipe-candidate/repair-bundle?organization_id=$ORG_ID&sandbox_run_id=$SANDBOX_RUN_ID" \
  | jq
```

Request repair:

```sh
curl -s -X POST "$BACKEND/api/daytona/sandboxes/repo-demo/recipes/$RECIPE_ID/recipe-candidate/repair" \
  -H "Content-Type: application/json" \
  -d "{\"organization_id\":\"$ORG_ID\",\"sandbox_run_id\":\"$SANDBOX_RUN_ID\",\"metadata\":{\"source\":\"local-repair-smoke\"}}" \
  | jq
```

Expected repair response:

- `agent_response.status` is `repaired`, `blocked`, or `no_change`
- `repair_attempt` is appended to recipe metadata
- when repaired, `recipe_candidate.source` becomes `codebase_agent_repair`
- when repaired, recipe generation stage becomes `candidate_repaired`
- `metadata.candidate_review.status` becomes `pending`
- the next step is to review the repaired candidate before verification

Record a human review decision:

```sh
curl -s -X POST "$BACKEND/api/daytona/sandboxes/repo-demo/recipes/$RECIPE_ID/recipe-candidate/review" \
  -H "Content-Type: application/json" \
  -d "{\"organization_id\":\"$ORG_ID\",\"candidate_id\":\"$CANDIDATE_ID\",\"decision\":\"approved\",\"notes\":\"Looks good after repair.\",\"metadata\":{\"source\":\"local-review-smoke\"}}" \
  | jq
```

Expected review response:

- `review_entry` contains the reviewer decision, notes, candidate id, repair attempt id, and timestamp
- `candidate_review.status` is `approved`, `rejected`, or `needs_changes`
- `candidate_review.candidate_diff` includes service command/cwd/port changes and env key changes
- approved repaired candidates move `workflow_state.next_action` to `verify_repaired_candidate`

## 6. UI Workflow State Contract

Every repo-demo recipe response includes `metadata.workflow_state`. The frontend
should prefer this computed state for button gating and phase labels instead of
deriving state separately from `code_indexing`, `recipe_generation`,
`sandbox_verification`, `repair_attempts`, and `candidate_reviews`.

Useful fields:

- `phase`: canonical phase such as `draft`, `indexing`, `index_complete`,
  `candidate_ready`, `verification_running`, `verification_failed`,
  `repaired_candidate_ready`, `verification_passed`, or `promoted`
- `next_action`: suggested next action such as `submit_index`,
  `generate_candidate`, `verify_candidate`, `request_candidate_repair`,
  `verify_repaired_candidate`, or `promote_candidate`
- `actions`: booleans for UI gating, including `can_submit_index`,
  `can_generate_candidate`, `can_verify_candidate`, `can_request_repair`,
  `can_review_candidate`, `can_promote`, and `can_launch`
- `requires_review` and `review_kind`: where human review should happen before
  continuing
- `ids`: current indexing job, repo index, candidate, sandbox run, and latest
  repair attempt ids
- `repair`: attempt count, max attempts, remaining attempts, and latest attempt
- `review`: current review status, whether review is required, and latest review id

Every repo-demo recipe response also includes `metadata.candidate_review`.
Frontend review panels should use:

- `candidate_review.status`
- `candidate_review.required`
- `candidate_review.latest_review`
- `candidate_review.candidate_diff`
- `candidate_review.repair_attempt_id`

## 7. Where To Inspect State

Hobbes Backend stores product-flow state:

- `daytona_demo_recipes`: draft, indexing metadata, candidate metadata, repair attempts, promotion state
- `daytona_sandboxes`: product verification sandboxes created for previewable demo apps
- `daytona_sandbox_runs`: verification run status, commands, logs, failure bundle, preview URL

hobbesCodebaseAgent stores indexing and repair execution state:

- `repo_index_jobs`: queued/running/completed index jobs
- `repo_indexes`: completed index manifests
- `code_chunks`: indexed code chunks and embeddings
- `sandbox_runs`: repair-agent sandbox sessions
- `sandbox_command_runs`: commands executed during repair-agent investigation

If a UI repair creates a Daytona sandbox but the Hobbes Backend
`daytona_sandboxes` table does not change, check hobbesCodebaseAgent's
`sandbox_runs` table. The repair sandbox is owned by codebase-agent; the
product verification sandbox is owned by Hobbes Backend.

## 8. Common Failure Modes

`Code indexing api request failed`

Check that `CODE_INDEXING_API_BASE_URL` points to the reachable codebase-agent
API from the backend runtime. If backend runs in Docker, `localhost:8001` usually
points back to the backend container; use `host.docker.internal:8001` on Docker
Desktop.

`POST /recipe-candidate/repair` returns `502`

Check `CODEBASE_AGENT_API_BASE_URL`, `CODEBASE_AGENT_RECIPE_REPAIR_PATH`, and
hobbesCodebaseAgent logs. This means Hobbes Backend could not get a valid repair
response from codebase-agent.

`POST /recipe-candidate/repair` returns `409`

Repair is only valid after a failed verification run. Also check that the
candidate id and sandbox run id still match the current recipe candidate, and
that the max repair attempt count has not been reached.

Index job stays `queued`

Check that the codebase-agent `index-worker` container is running and can reach
the database.

Verification run stays `queued`

Check Hobbes Backend logs. Verification is scheduled as a background task from
the backend process.

No preview URL

Check whether verification actually reached a running web service. A failed
startup can still produce useful command logs and a repair bundle, but no usable
preview URL.

## Current Testing Gaps

The following are still not fully one-click:

- creating a repo draft without frontend/org auth
- installing or selecting a GitHub App repo from a pure script
- multi-repo verification and cross-repo startup planning
- disposable DB provisioning for apps that require a real database
- fully automated success criteria for whether the previewed app is the right app

Near-term useful improvement:

- Add a `hobbesCodebaseAgent` helper script like
  `scripts/test_recipe_candidate_flow.py` that wraps the section 2 curl flow,
  polls the job, and prints candidate status, services, commands, env keys, and
  evidence summary.
