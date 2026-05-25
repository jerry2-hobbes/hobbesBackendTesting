# Daytona Hobbes Snapshot Runbook

Use this runbook whenever the bundled Hobbes sandbox data, assets, seed script, or platform code changes and the widget should keep the fast startup path.

## What The Prepared Snapshot Contains

The prepared snapshot is a Daytona image snapshot with:

- `/workspace/backend` copied from the local `hobbesBackend` checkout.
- `/workspace/frontend` copied from the local `hobbesPlatform` checkout.
- Backend Python dependencies installed with `uv sync --frozen --extra voice`.
- Frontend dependencies installed with `npm install`.
- Frontend same-origin API patches applied.
- Vite dependencies prewarmed with `npx vite optimize --force`.
- Local Postgres provisioned, migrated, and seeded.
- Demo assets from `backend/demo_assets` baked into the image.

Runtime launch should only create a sandbox from the prepared snapshot, start Postgres, start backend/frontend services, wait for readiness, and create the preview URL. It should not clone, install, migrate, seed, or write file overlays.

## Before Building

1. Make sure local backend changes are committed or intentionally present in the working tree.
2. Make sure `/Users/arjunathreya/Projects/work/hobbesPlatform` contains the frontend version to bake into the snapshot.
3. Run the local seed/data checks:

```bash
backend/.venv/bin/python -m pytest backend/tests/daytona_demo/test_gemini_live.py backend/tests/daytona_demo/test_daytona_service.py -q
```

4. Confirm the current snapshot env values:

```bash
rg -n "DAYTONA_HOBBES_SNAPSHOT_ID|DAYTONA_HOBBES_BASE_SNAPSHOT_ID" .env
```

Keep the old `DAYTONA_HOBBES_SNAPSHOT_ID` until the new snapshot has launched successfully.

## Build A Prepared Snapshot

Run this from the backend repo root:

```bash
backend/.venv/bin/python - <<'PY'
from __future__ import annotations

import base64
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from daytona import CreateSnapshotParams, Daytona, Image, Resources

repo_root = Path("/Users/arjunathreya/Projects/work/hobbesBackend")
frontend_root = Path("/Users/arjunathreya/Projects/work/hobbesPlatform")
sys.path.insert(0, str(repo_root / "backend"))

from daytona_demo.hobbes_recipe import build_hobbes_recipe_launch_plan  # noqa: E402

organization_id = "e8520687-c73b-4331-a6c1-e2fc534cdc20"
snapshot_name = "hobbes-prepared-demo-assets-" + datetime.now().strftime("%Y%m%d%H%M")
context_root = Path("/private/tmp") / f"hobbes-snapshot-context.{int(time.time())}"
backend_context = context_root / "backend"
frontend_context = context_root / "frontend"

backend_ignores = {
    ".git", ".env", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".DS_Store", "node_modules", "dist", "build", ".next", ".turbo", ".cache",
}
frontend_ignores = {
    ".git", ".env", ".env.local", ".env.development", ".env.production", "node_modules", "dist",
    "build", ".next", ".turbo", ".cache", "__pycache__", ".DS_Store",
}

def ignore_names(root: Path, names: list[str], ignored: set[str]) -> set[str]:
    return {name for name in names if name in ignored or name.endswith(".pyc")}

if context_root.exists():
    shutil.rmtree(context_root)
context_root.mkdir(parents=True)
print(f"Preparing snapshot context: {context_root}", flush=True)
shutil.copytree(repo_root, backend_context, ignore=lambda root, names: ignore_names(Path(root), names, backend_ignores))
shutil.copytree(frontend_root, frontend_context, ignore=lambda root, names: ignore_names(Path(root), names, frontend_ignores))

plan = build_hobbes_recipe_launch_plan(
    organization_id=organization_id,
    backend_branch=os.getenv("DAYTONA_HOBBES_BACKEND_BRANCH", "daytona_experiments"),
    frontend_branch=os.getenv("DAYTONA_HOBBES_FRONTEND_BRANCH", "main"),
)

def exports_block() -> str:
    return "".join(f"export {key}={value!r}\n" for key, value in plan["env_vars"].items())

def encoded_script(script: str) -> str:
    payload = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return f"printf %s {payload} | base64 -d > /tmp/hobbes-snapshot-step.sh && bash /tmp/hobbes-snapshot-step.sh"

def encoded_run(command: str, cwd: str | None = None) -> str:
    cd_line = f"cd /workspace/{cwd}\n" if cwd else ""
    return encoded_script(exports_block() + cd_line + command + "\n")

def encoded_multi(steps: list[dict[str, object]]) -> str:
    lines = [exports_block(), "set -euo pipefail\n"]
    for step in steps:
        lines.append(f"echo '--- {step['name']} ---'\n")
        cwd = step.get("cwd")
        if cwd:
            lines.append(f"cd /workspace/{cwd}\n")
        lines.append(str(step["command"]) + "\n")
    return encoded_script("".join(lines))

print(f"Creating Daytona snapshot: {snapshot_name}", flush=True)
image = Image.base(plan["base_image"])
image = image.run_commands(
    "apt-get update && apt-get install -y git curl bash ca-certificates openssh-client procps util-linux postgresql postgresql-contrib && rm -rf /var/lib/apt/lists/*",
    "curl -LsSf https://astral.sh/uv/install.sh | sh && ln -sf /root/.local/bin/uv /usr/local/bin/uv",
    "corepack enable || true",
)
image = image.add_local_dir(str(backend_context), "/workspace/backend")
image = image.add_local_dir(str(frontend_context), "/workspace/frontend")
image = image.workdir("/workspace")
image = image.env(plan["env_vars"])

setup_steps = plan["setup_steps"]
for step in setup_steps[:5]:
    image = image.run_commands(encoded_run(step["command"], step.get("cwd")))
image = image.run_commands(encoded_multi(setup_steps[5:]))
image = image.cmd(["sleep", "infinity"])

resources = plan["resources"]
params = CreateSnapshotParams(
    name=snapshot_name,
    image=image,
    resources=Resources(
        cpu=int(resources["cpu"]),
        memory=int(resources["memory"]),
        disk=int(resources["disk"]),
    ),
    entrypoint=["sleep", "infinity"],
    region_id="us",
)

def on_logs(chunk: str) -> None:
    text = chunk.rstrip()
    if text:
        print(f"[daytona build] {text}", flush=True)

snapshot = Daytona().snapshot.create(params, on_logs=on_logs, timeout=7200)
print("SNAPSHOT_CREATED", snapshot.name, snapshot.state, snapshot.id, flush=True)
print("SNAPSHOT_CONTEXT", context_root, flush=True)
PY
```

Copy the `SNAPSHOT_CREATED` name. The snapshot must end in `SnapshotState.ACTIVE`.

## Point The Backend At The New Snapshot

Update `.env`:

```dotenv
DAYTONA_HOBBES_SNAPSHOT_ID=<new-prepared-snapshot-name>
```

Then recreate the backend container so the env var is loaded:

```bash
cd backend
docker compose up -d --build fastapi
cd ..
```

Confirm the backend picked up the new value:

```bash
docker exec backend-fastapi-1 python -c "import os; print(os.getenv('DAYTONA_HOBBES_SNAPSHOT_ID'))"
curl -sS http://localhost:8000/health
```

## Validate The Quick Startup Path

Launch one sandbox directly through the API:

```bash
curl -sS -w '\nHTTP_STATUS=%{http_code}\nTOTAL_TIME=%{time_total}\n' \
  -H 'Authorization: Bearer demo' \
  -H 'Content-Type: application/json' \
  -X POST http://localhost:8000/api/daytona/sandboxes/launch-from-recipe \
  -d '{
    "organization_id":"e8520687-c73b-4331-a6c1-e2fc534cdc20",
    "snapshot_id":"<new-prepared-snapshot-name>",
    "create_timeout_seconds":900,
    "preview_expires_in_seconds":3600,
    "public":true
  }'
```

Expected diagnostics:

- `HTTP_STATUS=201`
- `diagnostics.launch_mode` is `snapshot`
- `diagnostics.sandbox_metadata.setup_skipped` is `true`
- `timing.clone_seconds` is `0`
- `timing.setup_seconds` is `0`
- `timing.file_overlay_seconds` is `0`
- `timing.snapshot_setup_steps` only starts Postgres
- Total time should usually be close to the service readiness time, not the old clone/install/setup time

Delete the validation sandbox after the launch:

```bash
backend/.venv/bin/python - <<'PY'
from daytona import Daytona

sandbox_id = "<validation-sandbox-id>"
client = Daytona()
sandbox = client.get(sandbox_id)
client.delete(sandbox)
print("deleted", sandbox_id)
PY
```

## Validate Through The Widget

Use this path after the backend and widget branches have deployed to staging.

Required staging backend env:

```dotenv
ENV=dev
DAYTONA_API_KEY=<daytona-api-key>
DAYTONA_WIDGET_LAUNCH_ENABLED=true
DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS=e8520687-c73b-4331-a6c1-e2fc534cdc20
DAYTONA_WIDGET_SANDBOX_TOKEN_SECRET=<optional-dedicated-token-secret>
DAYTONA_HOBBES_BACKEND_BRANCH=main
DAYTONA_HOBBES_FRONTEND_BRANCH=main
DAYTONA_HOBBES_SNAPSHOT_ID=hobbes-prepared-ramp-demo-202605071541
CLOUDFLARE_TURN_KEY_ID=<cloudflare-turn-key-id>
CLOUDFLARE_TURN_KEY_API_TOKEN=<cloudflare-turn-key-api-token>
```

If these are managed by CDK, update the staging Secrets Manager values after the new secrets exist:

```bash
aws secretsmanager put-secret-value \
  --region us-west-2 \
  --secret-id hihobbes-backend-dev-DaytonaApiKey \
  --secret-string '<daytona-api-key>'

aws secretsmanager put-secret-value \
  --region us-west-2 \
  --secret-id hihobbes-backend-dev-CloudflareTurn \
  --secret-string '{"keyId":"<cloudflare-turn-key-id>","apiToken":"<cloudflare-turn-key-api-token>"}'
```

Staging routes:

```text
https://staging.hihobbes.com/sandbox/demo
https://staging.hihobbes.com/sandbox/fullscreen/demo
```

Expected behavior:

- The widget accepts lead capture and starts the Gemini Live voice connection.
- The startup view shows the sandbox launch state until the browser stream is ready.
- The launch config endpoint reports `prepared_snapshot` and `setup_skipped: true`.
- The backend logs show `Widget Daytona launch completed` with `snapshot=hobbes-prepared-ramp-demo-202605071541`.
- The browser stream becomes interactive and the agent can observe, click, and narrate.
- The launch response includes a short-lived `sandbox_access_token`, and subsequent remote-browser calls use that token instead of broad user auth.
- Ending the session closes the remote browser and deletes the Daytona sandbox.

Useful checks:

```bash
curl -sS https://api-dev.hihobbes.com/api/widget/daytona/hobbes/launch-config
```

`DAYTONA_DEMO_AUTH_BYPASS=true` is still available as a dev-only internal escape hatch for Daytona route testing, but the public widget sandbox should not depend on it. The widget uses the scoped `sandbox_access_token` returned by the launch endpoint for sandbox/browser endpoints in both staging and production.

## Retire The Old Snapshot

Only delete the old prepared snapshot after the new snapshot launches successfully.

```bash
backend/.venv/bin/python - <<'PY'
from daytona import Daytona

old_snapshot_name = "<old-prepared-snapshot-name>"
client = Daytona()
snapshot = client.snapshot.get(old_snapshot_name)
client.snapshot.delete(snapshot)
print("deleted", old_snapshot_name)
PY
```

List remaining Hobbes snapshots:

```bash
backend/.venv/bin/python - <<'PY'
from daytona import Daytona

for snapshot in Daytona().snapshot.list().items:
    if snapshot.name.startswith("hobbes-prepared") or snapshot.name.startswith("hobbes-runtime"):
        print(snapshot.name, snapshot.state, snapshot.id)
PY
```

## Notes And Gotchas

- Do not use `/api/daytona/sandboxes/prepare-recipe` for the fast prepared snapshot path. That older flow tries to snapshot a running sandbox through an experimental SDK method, which has failed against newer Daytona API behavior.
- The image snapshot flow uses `Daytona().snapshot.create(CreateSnapshotParams(...))` and copies clean local backend/frontend contexts into the image.
- Keep local `.env`, `.git`, `.venv`, `node_modules`, and build output out of the snapshot context.
- Postgres provisioning, migration, and seeding must run in the same Docker build layer. If split across layers, Postgres stops before migration/seed and the build fails with a connection error.
- For prepared snapshot launches, file overlays should be skipped. If `file_overlay_seconds` is high, the backend is paying to rewrite files that should already be baked into the snapshot.
- Keep the old prepared snapshot until the new one has passed an API launch validation.
