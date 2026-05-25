# Daytona Hobbes Mock Infra Handoff

## Objective

Build the fastest credible path to launching Hobbes inside Daytona with realistic mock/local infrastructure, seeded demo data, and enough runtime metadata for the demo agent to guide a user through the product.

The immediate goal is **Hobbes-first**, not arbitrary customer repos. The architecture should still be shaped so it can generalize after the Hobbes path works.

The launch UX goal is aggressive: **a prepared Hobbes demo should become usable in roughly 10-20 seconds**. This is not realistic from a true cold start. It requires a prepare/snapshot path and eventually a warm pool.

## Core Thesis

Use a deterministic recipe as the runtime contract, then layer codebase intelligence on top.

- The recipe defines how to run the product.
- The runtime executes the recipe deterministically.
- A coding/codebase agent can later inspect repos and draft or update recipes.
- Demo launches should not depend on open-ended agent reasoning at runtime.
- Fast launches should not clone, install, migrate, or seed on the critical path.

This gives us reliability now and autonomy later.

## Engineering Scope

Own the sandbox/runtime reliability layer:

- Recipe schema and validation.
- Dependency runner for local/mock infrastructure.
- Hobbes backend/frontend launch from recipe.
- Postgres/Redis support.
- Migrations and seed data.
- Phase status, logs, and failure reporting.
- Snapshot timing and repeatability.
- Prepare-vs-launch separation.
- Parallel service startup.
- Warm/snapshot launch strategy.

## Current Manual MVP Runbook

This is the current hand-run flow for launching Hobbes Platform in Daytona and opening it inside the widget harness. This is not the final recipe/snapshot path. It is the working baseline the recipe work should replace.

### Local Prereqs

Run the Hobbes backend and widget locally.

```bash
export HOBBES_API_BASE_URL="http://localhost:8000"
export WIDGET_BASE_URL="http://localhost:5173"
export ORG_ID="<hobbes-organization-id>"
export GITHUB_TOKEN="<github-token-with-read-access-to-HiHobbes/hobbesPlatform>"
```

Backend health check:

```bash
curl -sS "$HOBBES_API_BASE_URL/health"
```

GitHub auth requirement:

- Private repo cloning currently requires `auth.type = "github_token"` in the launch payload.
- For exact MVP reproduction, use a fine-grained PAT or GitHub App installation token with read access to `HiHobbes/hobbesPlatform`.
- Minimum GitHub permission is `Contents: Read-only` on the repo.
- Do not share broad personal tokens. Prefer a short-lived GitHub App installation token once that path is wired end-to-end.
- The backend has GitHub App config support, but the manual `/launch` flow below expects the token to be passed in the request payload.

### Launch Hobbes Platform In Daytona

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/launch" \
  -H "Content-Type: application/json" \
  -d @- <<JSON | tee /tmp/hobbes-daytona-launch.json
{
  "organization_id": "$ORG_ID",
  "name": "hobbes-platform-demo",
  "public": true,
  "preview_expires_in_seconds": 3600,
  "create_timeout_seconds": 600,
  "repositories": [
    {
      "name": "platform",
      "repo_url": "https://github.com/HiHobbes/hobbesPlatform.git",
      "branch": "main",
      "path": "platform",
      "auth": {
        "type": "github_token",
        "token": "$GITHUB_TOKEN"
      }
    }
  ],
  "env_vars": {
    "VITE_API_BASE_URL": "https://api-dev.hihobbes.com"
  },
  "setup_steps": [
    {
      "name": "install platform deps",
      "cwd": "platform",
      "command": "npm install",
      "timeout_seconds": 1800
    }
  ],
  "services": [
    {
      "name": "platform",
      "cwd": "platform",
      "command": "npm run dev -- --host 0.0.0.0",
      "port": 5173,
      "preview": true,
      "primary": true,
      "readiness_timeout_seconds": 240
    }
  ]
}
JSON
```

Extract the launch IDs:

```bash
export SANDBOX_ID="$(jq -r '.sandbox_id' /tmp/hobbes-daytona-launch.json)"
export PREVIEW_URL="$(jq -r '.preview.url' /tmp/hobbes-daytona-launch.json)"

echo "$SANDBOX_ID"
echo "$PREVIEW_URL"
```

If the Daytona preview expires or shows Daytona auth, refresh it:

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/$SANDBOX_ID/preview" \
  -H "Content-Type: application/json" \
  -d @- <<JSON | tee /tmp/hobbes-daytona-preview.json
{
  "organization_id": "$ORG_ID",
  "port": 5173,
  "expires_in_seconds": 3600
}
JSON

export PREVIEW_URL="$(jq -r '.preview.url' /tmp/hobbes-daytona-preview.json)"
```

### Start The Controlled Remote Browser

The widget can show the raw preview iframe, but the agent needs the controlled remote browser path so backend-side clicks, scrolls, screenshots, WebRTC streaming, and voice actions all operate on the same browser state.

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/$SANDBOX_ID/remote-browser/session" \
  -H "Content-Type: application/json" \
  -d @- <<JSON | tee /tmp/hobbes-remote-browser.json
{
  "organization_id": "$ORG_ID",
  "url": "$PREVIEW_URL",
  "width": 1440,
  "height": 900,
  "device_scale_factor": 1.25
}
JSON
```

Extract the remote browser session:

```bash
export REMOTE_BROWSER_SESSION_ID="$(jq -r '.session_id' /tmp/hobbes-remote-browser.json)"
echo "$REMOTE_BROWSER_SESSION_ID"
```

### Open The Widget Harness

```bash
export ENCODED_PREVIEW_URL="$(python3 -c 'import os, urllib.parse; print(urllib.parse.quote(os.environ["PREVIEW_URL"], safe=""))')"
echo "$WIDGET_BASE_URL/daytona?sandboxId=$SANDBOX_ID&organizationId=$ORG_ID&previewUrl=$ENCODED_PREVIEW_URL"
```

Open the printed URL in the browser.

Widget test flow:

1. Click `Start Remote Browser` if the remote browser is not already attached.
2. Confirm the WebRTC stream appears and manual click/scroll works.
3. Test `Run Visual Agent` with a simple request such as `Go to the people view`.
4. Test `Start OpenAI Voice Control` for the stable current voice path.
5. Test `Start Gemini Live Control` only as an experimental comparison path. Current supported default is `gemini-2.5-flash-native-audio-preview-12-2025`; override with `GEMINI_LIVE_MODEL` only when validating model support.

### Useful Debug Commands

Backend logs:

```bash
docker logs backend-fastapi-1 --tail 220
```

Backend health:

```bash
curl -sS "$HOBBES_API_BASE_URL/health"
```

Daytona sandbox logs:

```bash
curl -sS "$HOBBES_API_BASE_URL/api/daytona/sandboxes/$SANDBOX_ID/logs?organization_id=$ORG_ID"
```

Remote browser observation:

```bash
curl -sS "$HOBBES_API_BASE_URL/api/daytona/sandboxes/$SANDBOX_ID/remote-browser/$REMOTE_BROWSER_SESSION_ID/observe?organization_id=$ORG_ID&quality=68&max_candidates=40"
```

## First Deliverable

Implement a Hobbes recipe-driven launch path:

```http
POST /api/daytona/sandboxes/launch-from-recipe
Content-Type: application/json

{
  "organization_id": "...",
  "recipe": "hobbes"
}
```

Expected response shape:

```json
{
  "sandbox_id": "...",
  "preview_url": "...",
  "phase_statuses": [
    { "name": "clone", "status": "completed" },
    { "name": "postgres", "status": "ready" },
    { "name": "migrate", "status": "completed" },
    { "name": "seed", "status": "completed" },
    { "name": "backend", "status": "ready" },
    { "name": "frontend", "status": "ready" }
  ],
  "demo_credentials": {
    "email": "demo@hihobbes.com",
    "password": "demo"
  },
  "diagnostics": {
    "logs_url": "...",
    "cold_start_seconds": 0,
    "snapshot_start_seconds": 0,
    "launch_mode": "snapshot"
  }
}
```

### Current Implementation Notes

The first Hobbes recipe path is implemented through the existing Daytona config runner with two modes:

- `prepare-recipe`: cold prepare that clones repos, installs dependencies, provisions Postgres, migrates, seeds, then creates a Daytona snapshot from the prepared sandbox.
- `launch-from-recipe`: cold launch by default, or snapshot launch when `snapshot_id` / `DAYTONA_HOBBES_SNAPSHOT_ID` is provided. Snapshot launch skips clone/install/migrate/seed.

Required backend environment:

```bash
export DAYTONA_API_KEY="<daytona-api-key>"
export DAYTONA_HOBBES_GITHUB_TOKEN="<github-token-with-read-access-to-HiHobbes/hobbesBackend-and-hobbesPlatform>"
```

JWT-based Daytona deployments can use `DAYTONA_JWT_TOKEN` plus `DAYTONA_ORGANIZATION_ID`
instead of `DAYTONA_API_KEY`. The recipe endpoints fail before sandbox creation if Daytona
auth is missing. Cold prepare/cold launch also fail early if the Hobbes GitHub token is missing.

As an alternative to `DAYTONA_HOBBES_GITHUB_TOKEN`, configure a GitHub App installation
that has Contents read access to both `HiHobbes/hobbesBackend` and `HiHobbes/hobbesPlatform`:

```bash
export DAYTONA_HOBBES_GITHUB_INSTALLATION_ID="<github-app-installation-id>"
# Optional, if you want the minted installation token scoped to specific repo IDs:
export DAYTONA_HOBBES_GITHUB_REPOSITORY_IDS="<backend-repo-id>,<frontend-repo-id>"
```

The backend validates that the installation can read both repositories before creating a
Daytona sandbox.

Check recipe readiness without creating a sandbox:

```bash
curl -sS "$HOBBES_API_BASE_URL/api/daytona/sandboxes/recipe/preflight?organization_id=$ORG_ID"
```

The response reports whether Daytona auth is configured, whether clone auth comes from
`DAYTONA_HOBBES_GITHUB_TOKEN` or `DAYTONA_HOBBES_GITHUB_INSTALLATION_ID`, whether a
snapshot is configured, and whether prepare/cold/snapshot launch are ready.

Optional branch/snapshot overrides:

```bash
export DAYTONA_HOBBES_BACKEND_BRANCH="daytona_experiments"
export DAYTONA_HOBBES_FRONTEND_BRANCH="main"
export DAYTONA_HOBBES_SNAPSHOT_ID="<prepared-hobbes-snapshot-id>"
```

When `DAYTONA_HOBBES_SNAPSHOT_ID` or request `snapshot_id` is provided, the launch path creates
the sandbox from that snapshot, skips clone/install/migrate/seed, injects env files, starts the
snapshot-local Postgres dependency plus backend/frontend services, and reports `launch_mode: "snapshot"`.

Prepare a snapshot:

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/prepare-recipe" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "organization_id": "$ORG_ID",
  "recipe": "hobbes",
  "snapshot_name": "hobbes-prepared-daytona-experiments"
}
JSON
```

Launch:

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/launch-from-recipe" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "organization_id": "$ORG_ID",
  "recipe": "hobbes"
}
JSON
```

Snapshot launch, once a prepared snapshot exists:

```bash
curl -sS -X POST "$HOBBES_API_BASE_URL/api/daytona/sandboxes/launch-from-recipe" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "organization_id": "$ORG_ID",
  "recipe": "hobbes",
  "snapshot_id": "$DAYTONA_HOBBES_SNAPSHOT_ID"
}
JSON
```

Runtime behavior:

- Prepare/cold launch clones `HiHobbes/hobbesBackend` and `HiHobbes/hobbesPlatform`.
- Fails before sandbox creation if a cold launch has no `DAYTONA_HOBBES_GITHUB_TOKEN` or request `github_token`.
- Prepare/cold launch installs backend and frontend dependencies.
- Prepare/cold launch starts local Postgres inside the Daytona sandbox.
- Prepare/cold launch creates backend tables and runs the demo seed script.
- Prepare/cold launch patches the cloned frontend to route `/api` through the Vite dev server to the sandbox-local backend.
- Prepare/cold launch patches the cloned frontend for demo auth and enables backend demo-token auth only when `DEMO_AUTH_BYPASS=true` and `ENV != prod`.
- Snapshot launch injects env files, starts Postgres, and starts backend/frontend services from the prepared filesystem.
- Launch starts backend readiness against `/health` and frontend readiness against `/`.

## Recipe Contract

Start with a `daytona-demo.yaml` schema. It should be explicit and boring. Do not try to infer everything in the runtime path yet.

Example shape:

```yaml
name: hobbes

repositories:
  - name: frontend
    repo_url: git@github.com:HiHobbes/hobbesPlatform.git
    branch: main
    path: frontend

dependencies:
  postgres:
    image: postgres:16
    database: hobbes_demo
    username: demo
    password: demo
    env:
      DATABASE_URL: postgres://demo:demo@localhost:5432/hobbes_demo

  redis:
    image: redis:7
    env:
      REDIS_URL: redis://localhost:6379/0

env:
  NODE_ENV: development
  DEMO_AUTH_BYPASS: "true"

setup_steps:
  - name: install frontend
    cwd: frontend
    command: npm install

  - name: migrate database
    cwd: frontend
    command: npm run db:migrate

  - name: seed demo data
    cwd: frontend
    command: npm run db:seed:demo

services:
  - name: frontend
    cwd: frontend
    command: npm run dev -- --host 0.0.0.0
    port: 5173
    primary: true
    health_check:
      url: http://localhost:5173
      expect_status: 200

demo_users:
  - email: demo@hihobbes.com
    password: demo

snapshot:
  after:
    - install frontend
    - migrate database
    - seed demo data

prepare:
  cache_key: hobbes-main-v1
  snapshot_after:
    - install frontend
    - migrate database
    - seed demo data

launch:
  from_snapshot: true
  target_ready_seconds: 20
  start_parallel: true
  services:
    - postgres
    - redis
    - frontend
```

## Fast Launch Strategy

Do not treat every demo launch as a cold environment build. Use two phases.

### Prepare Phase

This can take minutes and should happen ahead of the user-facing demo.

Prepare should:

- Clone repositories.
- Install package dependencies.
- Pull/build Docker images if needed.
- Start local dependencies.
- Run migrations.
- Seed demo data.
- Generate demo context metadata.
- Create a Daytona snapshot.

### Launch Phase

This is the user-facing path and should target 10-20 seconds once snapshots are working.

Launch should:

- Start from a prepared snapshot.
- Inject only per-demo/session env values.
- Start dependencies and app services in parallel.
- Run readiness checks concurrently.
- Return the preview URL as soon as the primary service is ready.

Do not run full installs, migrations, or seed scripts during launch unless no snapshot exists.

### Timing Targets

- Cold prepare: 3-10 minutes is acceptable for Hobbes MVP.
- Snapshot launch: 15-45 seconds initially.
- Optimized snapshot launch: 10-20 seconds.
- Warm pool assignment: 1-5 seconds.

### Warm Pool

After snapshot launch works, add a small warm pool for near-instant demos:

- `ready`: assigned preview URL immediately.
- `warm`: services already started but unassigned.
- `snapshot`: fallback path when warm capacity is exhausted.

Warm pools are optional for the first Hobbes proof, but the recipe/runtime should not make them hard to add.

### Service Supervisor

Avoid serialized startup commands. Use a single process supervisor inside the snapshot:

- `docker compose up`, if Hobbes services are compose-friendly.
- `supervisord`, `honcho`, `overmind`, or a small custom runner.
- Health checks should run concurrently.

The launch path should start all required services with one command or one parallelized runner invocation.

### Pre-Seeded Database

The fastest launch path uses a pre-seeded database in the snapshot.

If per-demo isolation is required, prefer:

- copying from a template DB,
- restoring a small dump,
- or using a fresh demo org/user namespace inside the seeded DB.

Do not run full migrations and full seed scripts on every launch if the target is 10-20 seconds.

## Mock Infra Priorities

### P0: Postgres

Postgres is the most important dependency because demos need realistic product data.

Requirements:

- Start a local Postgres service inside Daytona.
- Generate and inject `DATABASE_URL`.
- Run migrations.
- Run seed commands.
- Surface migration/seed logs.
- Fail clearly when migrations or seeds fail.

### P0: Seed Data

A blank app is not demoable. Hobbes needs seeded data for the actual demo surfaces:

- Demo organization.
- Demo user or auth bypass.
- People.
- Sessions.
- Session details/moments.
- Knowledge gaps.
- Any records needed for the sidebar/pages to look populated.

### P1: Redis

Add Redis if Hobbes requires it for startup or common flows.

Requirements:

- Start Redis locally.
- Inject `REDIS_URL`.
- Support disabling Redis if not needed for demo.

### P1: Safe External API Mocks

Add after Postgres/Redis are working.

Default dangerous integrations to no-op:

- Email.
- Billing.
- Slack/CRM writes.
- Webhooks.
- Any customer-data export.

Example future shape:

```yaml
mocks:
  external_apis:
    - name: stripe
      env_var: STRIPE_API_BASE
      mode: fixture
      fixture_dir: mocks/stripe

    - name: sendgrid
      env_var: SENDGRID_API_BASE
      mode: no_op
```

## Aggressive Timeline

### Day 1: Recipe + Launch Contract

- Define recipe schema.
- Split recipe execution into `prepare` and `launch` phases.
- Add validation with actionable errors.
- Add `launch-from-recipe` endpoint.
- Add `prepare-recipe` endpoint or internal job path.
- Create initial Hobbes recipe.
- Add phase status model.

Success criteria:

- API accepts the Hobbes recipe.
- Setup phases start executing.
- Runtime can distinguish cold prepare from user-facing launch.
- Failure states include phase name and logs.

### Day 2: Postgres + Seed Path

- Add Postgres dependency support.
- Inject DB env vars.
- Run migrations.
- Add first useful Hobbes seed script or seed SQL.

Success criteria:

- Hobbes can boot against Daytona-local Postgres.
- The app has non-empty demo data.

### Day 3: Full Hobbes Runtime

- Start backend service if needed.
- Start frontend service.
- Add readiness checks.
- Return preview URL.
- Snapshot after install/migrate/seed.
- Start launch services in parallel from the snapshot path.

Success criteria:

- One API call produces a usable Hobbes preview URL.
- Cold-start and snapshot-start timing are recorded.
- Snapshot launch avoids install/migration/seed on the critical path.

### Day 4: Demo Context

- Add a small runtime metadata artifact for the agent.
- Include routes, demo users, known demo surfaces, and seeded scenarios.
- Feed this metadata to the demo agent separately from runtime recipe internals.

Example:

```json
{
  "routes": ["/people", "/analytics/sessions", "/knowledge-gaps"],
  "demo_users": [{ "email": "demo@hihobbes.com" }],
  "demo_surfaces": [
    "People",
    "Sessions",
    "Knowledge Gaps"
  ],
  "safe_actions": [
    "navigate",
    "click",
    "scroll",
    "inspect"
  ]
}
```

Success criteria:

- Agent can use seeded Hobbes context to demo People, Sessions, and Knowledge Gaps.

### Day 5: Reliability Pass

- Add smoke test for launch.
- Add failure reporting for missing env vars, port conflicts, migration errors, and service health failures.
- Document remaining real secrets or manual config.
- Confirm repeated launches work.
- Measure and report prepare time vs launch time.
- Identify whether warm pools are needed to hit sub-10-second perceived launch.

Success criteria:

- Hobbes launch is repeatable.
- Failures are debuggable without SSHing into the sandbox.
- We can demo end-to-end through the widget.
- Snapshot launch is materially faster than cold prepare.

## Acceptance Criteria

The sprint is successful when:

- Hobbes launches from a recipe, not a hand-built payload.
- Local/mock Postgres is used.
- Demo data is seeded.
- Frontend preview URL works.
- Setup phases and logs are visible.
- Runtime has separate prepare and launch paths.
- Launch from snapshot does not run install/migrate/seed.
- Agent can demo at least:
  - People view.
  - A person profile or session.
  - Knowledge Gaps.
- Snapshot startup is materially faster than cold start.
- We have measured cold prepare, snapshot launch, and expected warm-pool timing.

## What Not To Do Yet

Avoid these until the Hobbes recipe path works:

- Fully generic arbitrary-repo support.
- Pure automatic repo inference.
- Full external API mocking framework.
- Multi-cloud sandbox abstraction.
- Perfect auth flows.
- Production-grade permissions/security hardening.

## Later: Codebase Agent

Once recipes work, add a codebase agent that drafts recipes.

Inputs:

- `.env.example`
- `docker-compose.yml`
- package scripts.
- README.
- CI configs.
- ORM/migration configs.
- Existing seed scripts.

Outputs:

```json
{
  "status": "draft",
  "confidence": 0.78,
  "findings": {
    "package_manager": "npm",
    "frontend_script": "dev",
    "database": "postgres",
    "migrations": "npm run db:migrate",
    "seed_command": "npm run db:seed:demo"
  },
  "missing": [
    "OPENAI_API_KEY",
    "SUPABASE_SERVICE_ROLE_KEY"
  ],
  "risks": [
    "Auth depends on hosted Supabase unless bypass flag is enabled."
  ]
}
```

Important: the codebase agent should generate and improve the recipe. The runtime should still execute the recipe deterministically.

## Guiding Principle

Do not optimize for magic first. Optimize for a reliable Hobbes launch with realistic data. Once that works, make recipe creation increasingly autonomous.
