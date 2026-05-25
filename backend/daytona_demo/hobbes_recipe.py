"""Hobbes-specific Daytona recipe assembly."""

from __future__ import annotations

import base64
import os
import shlex
from pathlib import Path
from typing import Any

from .customer_recipe import (
    CustomerDemoAgentSpec,
    CustomerDemoEnvFileSpec,
    CustomerDemoOverlaySourceSpec,
    CustomerDemoRecipe,
    CustomerDemoRepositorySpec,
    CustomerDemoResourcesSpec,
    CustomerDemoServiceSpec,
    CustomerDemoSetupStepSpec,
    CustomerDemoSnapshotSpec,
    CustomerDemoSpec,
    CustomerDemoWidgetSpec,
)
from .repo_demo import _postgres_setup_step

HOBBES_RECIPE_DATABASE_URL = "postgresql://hobbes_demo:hobbes_demo@127.0.0.1:5432/hobbes_demo"
HOBBES_RECIPE_DEMO_EMAIL = "demo@hihobbes.com"
HOBBES_RECIPE_DEMO_PASSWORD = "demo"
HOBBES_RECIPE_DEMO_ORGANIZATION_ID = "e8520687-c73b-4331-a6c1-e2fc534cdc20"
DEFAULT_HOBBES_BACKEND_REPO_URL = "https://github.com/HiHobbes/hobbesBackend.git"
DEFAULT_HOBBES_FRONTEND_REPO_URL = "https://github.com/HiHobbes/hobbesPlatform.git"
_OPTIONAL_SANDBOX_BACKEND_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_ORG_ASK_MODEL",
)


def build_hobbes_recipe_launch_plan(
    *,
    organization_id: str,
    backend_repo_url: str = DEFAULT_HOBBES_BACKEND_REPO_URL,
    frontend_repo_url: str = DEFAULT_HOBBES_FRONTEND_REPO_URL,
    backend_branch: str | None = "daytona_experiments",
    frontend_branch: str | None = "main",
    github_token: str | None = None,
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble",
    preview_expires_in_seconds: int = 3600,
    public: bool = True,
    create_timeout_seconds: int = 900,
) -> dict[str, Any]:
    """Build the Hobbes-first deterministic recipe from the handoff doc."""

    from .customer_recipe_registry import HOBBES_RECIPE_ID, build_customer_demo_recipe_launch_plan

    return build_customer_demo_recipe_launch_plan(
        recipe_id=HOBBES_RECIPE_ID,
        organization_id=organization_id,
        github_token=github_token,
        backend_repo_url=backend_repo_url,
        frontend_repo_url=frontend_repo_url,
        backend_branch=backend_branch,
        frontend_branch=frontend_branch,
        base_image=base_image,
        preview_expires_in_seconds=preview_expires_in_seconds,
        public=public,
        create_timeout_seconds=create_timeout_seconds,
    )


def build_hobbes_customer_demo_recipe(
    *,
    backend_repo_url: str = DEFAULT_HOBBES_BACKEND_REPO_URL,
    frontend_repo_url: str = DEFAULT_HOBBES_FRONTEND_REPO_URL,
    backend_branch: str | None = "daytona_experiments",
    frontend_branch: str | None = "main",
    base_image: str = "mcr.microsoft.com/playwright:v1.51.1-noble",
    preview_expires_in_seconds: int = 3600,
    public: bool = True,
    create_timeout_seconds: int = 900,
) -> CustomerDemoRecipe:
    """Return the current Hobbes/Ramp demo as an explicit customer recipe."""

    backend_env = _hobbes_recipe_backend_env()
    frontend_env = {
        "VITE_API_BASE_URL": "__HOBBES_SAME_ORIGIN__",
        "VITE_USE_API_BACKEND": "true",
        "VITE_DEMO_AUTH_BYPASS": "true",
        "VITE_DEMO_AUTH_TOKEN": "demo",
        "VITE_DEMO_ORGANIZATION_ID": HOBBES_RECIPE_DEMO_ORGANIZATION_ID,
    }
    env_vars = {
        **backend_env,
        **frontend_env,
        "HOBBES_SANDBOX": "true",
        "NODE_ENV": "development",
    }
    postgres_step = _postgres_setup_step()
    postgres_step["cwd"] = "backend"
    postgres_snapshot_step = _postgres_start_step()
    postgres_snapshot_step["cwd"] = "backend"

    return CustomerDemoRecipe(
        id="hobbes",
        customer_key="hobbes",
        display_name="Hobbes Ramp Demo",
        version="2026-05-legacy",
        status="active",
        organization_id=HOBBES_RECIPE_DEMO_ORGANIZATION_ID,
        repositories=[
            CustomerDemoRepositorySpec(
                name="backend",
                repo_url=backend_repo_url,
                branch=backend_branch,
                path="backend",
                shallow_clone=True,
            ),
            CustomerDemoRepositorySpec(
                name="frontend",
                repo_url=frontend_repo_url,
                branch=frontend_branch,
                path="frontend",
                shallow_clone=True,
            ),
        ],
        file_overlay_sources=[
            CustomerDemoOverlaySourceSpec(
                source_root=".",
                destination_root="backend/backend",
                files=_hobbes_recipe_backend_overlay_paths(),
                tree_paths=["demo_assets"],
            )
        ],
        env_files=[
            CustomerDemoEnvFileSpec(
                path="frontend/.env.local",
                variables=frontend_env,
            ),
            CustomerDemoEnvFileSpec(
                path="backend/backend/.env",
                variables=backend_env,
            ),
        ],
        setup_steps=[
            CustomerDemoSetupStepSpec(
                name="install backend",
                command=(
                    "if ! command -v uv >/dev/null 2>&1; then "
                    "curl -LsSf https://astral.sh/uv/install.sh | UV_INSTALL_DIR=/usr/local/bin sh; "
                    "fi && "
                    "uv sync --frozen --extra voice && "
                    ".venv/bin/python -m compileall -q ."
                ),
                cwd="backend/backend",
                timeout_seconds=1800,
            ),
            CustomerDemoSetupStepSpec(
                name="install frontend",
                command="npm install",
                cwd="frontend",
                timeout_seconds=1800,
            ),
            CustomerDemoSetupStepSpec(**_frontend_daytona_backend_proxy_step()),
            CustomerDemoSetupStepSpec(**_frontend_demo_auth_bypass_step()),
            CustomerDemoSetupStepSpec(**_frontend_vite_optimize_step()),
            CustomerDemoSetupStepSpec(**postgres_step),
            CustomerDemoSetupStepSpec(
                name="migrate database",
                command=(
                    ".venv/bin/python -c "
                    + shlex.quote(
                        "import asyncio; "
                        "from db.postgres.postgres_database import PostgresDatabase; "
                        "asyncio.run(PostgresDatabase().connect())"
                    )
                ),
                cwd="backend/backend",
                timeout_seconds=300,
            ),
            CustomerDemoSetupStepSpec(
                name="seed demo data",
                command=".venv/bin/python -m scripts.seed_database",
                cwd="backend/backend",
                timeout_seconds=600,
            ),
        ],
        snapshot=CustomerDemoSnapshotSpec(
            setup_steps=[CustomerDemoSetupStepSpec(**postgres_snapshot_step)],
            prepared_snapshot_id_env="DAYTONA_HOBBES_SNAPSHOT_ID",
            base_snapshot_id_env="DAYTONA_HOBBES_BASE_SNAPSHOT_ID",
            skip_setup_when_prepared=True,
        ),
        services=[
            CustomerDemoServiceSpec(
                name="backend",
                command=".venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8000",
                cwd="backend/backend",
                port=8000,
                readiness_path="/health",
                env_vars=backend_env,
                readiness_timeout_seconds=240,
                preview=False,
                primary=False,
            ),
            CustomerDemoServiceSpec(
                name="frontend",
                command="npm run dev -- --host 0.0.0.0 --port 5173 --strictPort",
                cwd="frontend",
                port=5173,
                readiness_path="/",
                env_vars=frontend_env,
                readiness_timeout_seconds=240,
                preview=True,
                primary=True,
            ),
        ],
        env_vars=env_vars,
        name="hobbes-recipe-demo",
        base_image=base_image,
        resources=CustomerDemoResourcesSpec(cpu=4, memory=8, disk=10),
        language="javascript",
        preview_expires_in_seconds=preview_expires_in_seconds,
        public=public,
        create_timeout_seconds=create_timeout_seconds,
        demo=CustomerDemoSpec(
            credentials={
                "email": HOBBES_RECIPE_DEMO_EMAIL,
                "password": HOBBES_RECIPE_DEMO_PASSWORD,
            },
            routes=["/accounts", "/people", "/analytics/sessions", "/knowledge-gaps"],
            demo_surfaces=["Accounts", "People", "Sessions", "Knowledge Gaps"],
            safe_actions=["navigate", "click", "scroll", "inspect"],
            assets=[
                "demo_assets/security/soc2-security-packet.md",
                "demo_assets/security/data-retention-faq.md",
                "demo_assets/sales/pricing-packaging-one-pager.md",
                "demo_assets/product/crm-migration-checklist.md",
                "demo_assets/product/hobbes-demo-workspace-tour.md",
                "demo_assets/videos/hobbes-demo-workspace-tour.mp4",
                "demo_assets/thumbnails/hobbes-session-thumb.svg",
            ],
        ),
        widget=CustomerDemoWidgetSpec(
            launch_paths=[
                "/api/widget/daytona/hobbes/launch",
                "/api/widget/daytona/hobbes/launch-config",
            ],
            sandbox_routes=["/sandbox/ramp", "/sandbox/:slug", "/sandbox/fullscreen/:slug"],
            content_title="Live Hobbes demo",
            ai_context="Live Hobbes demo browser",
            allowed_actions=["navigate", "click", "scroll", "inspect"],
        ),
        agent=CustomerDemoAgentSpec(
            persona="Hobbes AI sales agent for the Hobbes product demo",
            route_map=["/accounts", "/people", "/analytics/sessions", "/knowledge-gaps"],
            demo_tracks=["startup finance evaluation", "security review", "accounting migration"],
            suggested_questions=[
                "Show me active Ramp buyer sessions",
                "What questions are creating knowledge gaps?",
                "Open the people view for finance buyers",
            ],
            safe_actions=["navigate", "click", "scroll", "inspect"],
        ),
        approvals=[
            "repo_access",
            "runtime_env",
            "setup_commands",
            "file_overlays",
            "seed_data",
            "public_preview",
        ],
    )


def build_customer_demo_launch_plan(
    *,
    recipe: CustomerDemoRecipe,
    organization_id: str,
    github_token: str | None = None,
) -> dict[str, Any]:
    """Convert a customer recipe into the existing Daytona launch contract."""

    repositories = [_dump_repository(repo) for repo in recipe.repositories]
    if github_token:
        auth = {
            "type": "github_token",
            "token": github_token,
            "username": "x-access-token",
        }
        for repo in repositories:
            repo["auth"] = auth

    return {
        "organization_id": organization_id,
        "repositories": repositories,
        "file_overlays": _customer_recipe_file_overlays(recipe),
        "env_files": [_dump_env_file(env_file) for env_file in recipe.env_files],
        "setup_steps": [_dump_setup_step(step) for step in recipe.setup_steps],
        "snapshot_setup_steps": [
            _dump_setup_step(step) for step in recipe.snapshot.setup_steps
        ],
        "services": [_dump_service(service) for service in recipe.services],
        "env_vars": dict(recipe.env_vars),
        "name": recipe.name,
        "base_image": recipe.base_image,
        "resources": recipe.resources.model_dump(),
        "language": recipe.language,
        "preview_expires_in_seconds": recipe.preview_expires_in_seconds,
        "public": recipe.public,
        "create_timeout_seconds": recipe.create_timeout_seconds,
        "demo": _dump_legacy_demo(recipe.demo),
    }


def _hobbes_recipe_backend_env() -> dict[str, str]:
    backend_env = {
        "ENV": "dev",
        "ENVIRONMENT": "development",
        "DATABASE_TYPE": "postgres",
        "DATABASE_URL": HOBBES_RECIPE_DATABASE_URL,
        "SUPABASE_DB_HOST": "127.0.0.1",
        "SUPABASE_DB_PORT": "5432",
        "SUPABASE_DB_NAME": "hobbes_demo",
        "SUPABASE_DB_USER": "hobbes_demo",
        "SUPABASE_DB_PASSWORD": "hobbes_demo",
        "JWT_SECRET_KEY": "daytona-demo-secret",
        "JWT_DURATION_MINUTES": "1440",
        "REDIS_ENABLED": "false",
        "LANGFUSE_ENABLED": "false",
        "HOBBES_DEMO_MODE": "true",
        "HOBBES_DEMO_MOCK_EXTERNALS": "true",
        "DEMO_AUTH_BYPASS": "true",
        "DEMO_AUTH_EMAIL": HOBBES_RECIPE_DEMO_EMAIL,
        "CORS_ALLOW_ORIGIN_REGEX": (
            r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|"
            r"https://[a-zA-Z0-9-]+\.daytonaproxy[0-9]+\.net)$"
        ),
    }
    for key in _OPTIONAL_SANDBOX_BACKEND_ENV_KEYS:
        value = os.getenv(key, "").strip()
        if value:
            backend_env[key] = value
    return backend_env


def _dump_repository(repository: CustomerDemoRepositorySpec) -> dict[str, Any]:
    return repository.model_dump()


def _dump_env_file(env_file: CustomerDemoEnvFileSpec) -> dict[str, Any]:
    dumped = env_file.model_dump()
    if dumped.get("content") is None:
        dumped.pop("content", None)
    return dumped


def _dump_setup_step(step: CustomerDemoSetupStepSpec) -> dict[str, Any]:
    dumped = step.model_dump()
    if not dumped.get("env_vars"):
        dumped.pop("env_vars", None)
    if dumped.get("agent_remediation") is None:
        dumped.pop("agent_remediation", None)
    if dumped.get("cwd") is None:
        dumped.pop("cwd", None)
    if dumped.get("name") is None:
        dumped.pop("name", None)
    return dumped


def _dump_service(service: CustomerDemoServiceSpec) -> dict[str, Any]:
    dumped = service.model_dump()
    if dumped.get("cwd") is None:
        dumped.pop("cwd", None)
    return dumped


def _dump_legacy_demo(demo: CustomerDemoSpec) -> dict[str, Any]:
    return demo.model_dump(
        include={"credentials", "routes", "demo_surfaces", "safe_actions"},
        exclude_defaults=True,
    )


def _customer_recipe_file_overlays(recipe: CustomerDemoRecipe) -> list[dict[str, str]]:
    overlays: list[dict[str, str]] = []
    backend_root = Path(__file__).resolve().parents[1]

    for source in recipe.file_overlay_sources:
        source_root = Path(source.source_root)
        if not source_root.is_absolute():
            source_root = backend_root / source.source_root

        for relative_path in source.files:
            overlays.append(
                _read_overlay_file(
                    source_path=source_root / relative_path,
                    destination_path=f"{source.destination_root}/{relative_path}",
                )
            )

        for tree_path in source.tree_paths:
            tree_root = source_root / tree_path
            if not tree_root.exists():
                continue
            for asset_path in sorted(tree_root.rglob("*")):
                if asset_path.is_file():
                    relative_path = asset_path.relative_to(source_root).as_posix()
                    overlays.append(
                        _read_overlay_file(
                            source_path=asset_path,
                            destination_path=f"{source.destination_root}/{relative_path}",
                        )
                    )

    return overlays


def _read_overlay_file(*, source_path: Path, destination_path: str) -> dict[str, str]:
    try:
        content = source_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return {
            "path": destination_path,
            "content_base64": base64.b64encode(source_path.read_bytes()).decode("ascii"),
        }
    return {
        "path": destination_path,
        "content": content,
    }


def _hobbes_recipe_backend_overlay_paths() -> list[str]:
    return [
        "auth/services.py",
        "auth/supabase_auth.py",
        "daytona_demo/customer_recipe.py",
        "daytona_demo/customer_recipe_registry.py",
        "daytona_demo/hobbes_recipe.py",
        "daytona_demo/repo_demo.py",
        "daytona_demo/service.py",
        "db/postgres/postgres_database.py",
        "demo/__init__.py",
        "demo/config.py",
        "demo/router.py",
        "main.py",
        "organizations/schemas.py",
        "prompt_versions/router.py",
        "scripts/seed_database.py",
        "widget/daytona_launch.py",
        "widget/gemini_live_prompts.py",
    ]


def _hobbes_recipe_backend_file_overlays() -> list[dict[str, str]]:
    """Overlay local backend fixes into the cloned branch used by Daytona."""

    return _customer_recipe_file_overlays(build_hobbes_customer_demo_recipe())


def _frontend_demo_auth_bypass_step() -> dict[str, Any]:
    script = r"""
const fs = require("fs");
const path = require("path");

const authFile = path.join(process.cwd(), "src/lib/api/auth.ts");
if (!fs.existsSync(authFile)) {
  console.log("hobbes demo auth bypass skipped; src/lib/api/auth.ts not found");
  process.exit(0);
}
const source = fs.readFileSync(authFile, "utf8");
if (source.includes("VITE_DEMO_AUTH_BYPASS")) {
  console.log("hobbes demo auth bypass already configured");
  process.exit(0);
}

const marker = "  async initializeAuth(): Promise<AuthUser | null> {\n";
const insert = `  async initializeAuth(): Promise<AuthUser | null> {
    if (import.meta.env.VITE_DEMO_AUTH_BYPASS === "true") {
      const token = import.meta.env.VITE_DEMO_AUTH_TOKEN || "demo";
      apiClient.setAuthToken(token);
      this.storeAuthToken(token);
      return {
        id: "00000000-0000-0000-0000-000000000001",
        email: "demo@hihobbes.com",
        displayName: "Hobbes Demo",
        email_verified: true,
        photoURL: null,
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };
    }
`;
if (!source.includes(marker)) {
  throw new Error("Could not find AuthService.initializeAuth marker for demo bypass patch.");
}
fs.writeFileSync(authFile, source.replace(marker, insert));
console.log("hobbes frontend demo auth bypass configured");
""".strip()
    return {
        "name": "configure frontend demo auth bypass",
        "command": f"node -e {shlex.quote(script)}",
        "cwd": "frontend",
        "timeout_seconds": 120,
    }


def _frontend_daytona_backend_proxy_step() -> dict[str, Any]:
    script = r"""
const fs = require("fs");
const path = require("path");

const root = process.cwd();
const backendTarget = "http://127.0.0.1:8000";

function patchViteConfig() {
  const viteFile = path.join(root, "vite.config.ts");
  const before = fs.readFileSync(viteFile, "utf8");
  if (before.includes(`target: "${backendTarget}"`) || before.includes(`target: '${backendTarget}'`)) {
    return false;
  }
  const proxy = `    server: {
      proxy: {
        "/api": {
          target: "${backendTarget}",
          changeOrigin: true,
        },
      },
    },
`;
  const marker = "  return {\n";
  if (!before.includes(marker)) {
    throw new Error("Could not find Vite return block for Daytona backend proxy patch.");
  }
  fs.writeFileSync(viteFile, before.replace(marker, marker + proxy));
  return true;
}

function patchPlatformApiClient() {
  const clientFile = path.join(root, "src/lib/api/client.ts");
  if (!fs.existsSync(clientFile)) {
    return false;
  }
  const before = fs.readFileSync(clientFile, "utf8");
  if (before.includes("__HOBBES_SAME_ORIGIN__")) {
    return false;
  }
  const marker = "    this.baseURL = baseURL.replace(/\\/$/, ''); // Remove trailing slash\n";
  const replacement = "    const resolvedBaseURL = baseURL === '__HOBBES_SAME_ORIGIN__' ? window.location.origin : baseURL;\n    this.baseURL = resolvedBaseURL.replace(/\\/$/, ''); // Remove trailing slash\n";
  if (!before.includes(marker)) {
    throw new Error("Could not find ApiClient constructor marker for same-origin patch.");
  }
  fs.writeFileSync(clientFile, before.replace(marker, replacement));
  return true;
}

function patchWidgetApiClient() {
  const clientFile = path.join(root, "src/widget/lib/apiClient.ts");
  if (!fs.existsSync(clientFile)) {
    return false;
  }
  const before = fs.readFileSync(clientFile, "utf8");
  if (before.includes("resolvedApiBaseUrl")) {
    return false;
  }
  const marker = "const API_BASE_URL = getEnvVar('VITE_API_BASE_URL');\n\nexport const buildUrl = (path: string): string => {\n  const base = API_BASE_URL?.replace(/\\/$/, '') || '';";
  const replacement = "const API_BASE_URL = getEnvVar('VITE_API_BASE_URL');\nconst resolvedApiBaseUrl = API_BASE_URL === '__HOBBES_SAME_ORIGIN__' ? window.location.origin : API_BASE_URL;\n\nexport const buildUrl = (path: string): string => {\n  const base = resolvedApiBaseUrl?.replace(/\\/$/, '') || '';";
  if (!before.includes(marker)) {
    throw new Error("Could not find widget apiClient marker for same-origin patch.");
  }
  fs.writeFileSync(clientFile, before.replace(marker, replacement));
  return true;
}

function patchOrgAskStream() {
  const streamFile = path.join(root, "src/lib/orgAskStream.ts");
  if (!fs.existsSync(streamFile)) {
    return false;
  }
  const before = fs.readFileSync(streamFile, "utf8");
  if (before.includes("RAW_API_BASE_URL")) {
    return false;
  }
  const marker = "export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\\/?$/, '');";
  const replacement = "const RAW_API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';\nexport const API_BASE_URL = RAW_API_BASE_URL === '__HOBBES_SAME_ORIGIN__' ? window.location.origin : RAW_API_BASE_URL.replace(/\\/?$/, '');";
  if (!before.includes(marker)) {
    return false;
  }
  fs.writeFileSync(streamFile, before.replace(marker, replacement));
  return true;
}

const changed = [];
if (patchViteConfig()) changed.push("vite.config.ts");
if (patchPlatformApiClient()) changed.push("src/lib/api/client.ts");
if (patchWidgetApiClient()) changed.push("src/widget/lib/apiClient.ts");
if (patchOrgAskStream()) changed.push("src/lib/orgAskStream.ts");
console.log(`hobbes frontend backend proxy configured; changed=${changed.length ? changed.join(",") : "none"}`);
""".strip()
    return {
        "name": "configure frontend backend proxy",
        "command": f"node -e {shlex.quote(script)}",
        "cwd": "frontend",
        "timeout_seconds": 120,
    }


def _frontend_vite_optimize_step() -> dict[str, Any]:
    return {
        "name": "prewarm frontend dependencies",
        "command": "npx vite optimize --force",
        "cwd": "frontend",
        "timeout_seconds": 300,
    }


def _postgres_start_step() -> dict[str, Any]:
    command = """
set -euo pipefail
service postgresql start
for i in $(seq 1 30); do
  pg_isready -h 127.0.0.1 -p 5432 -d hobbes_demo -U hobbes_demo && exit 0
  sleep 1
done
pg_isready -h 127.0.0.1 -p 5432 -d hobbes_demo -U hobbes_demo
""".strip()
    return {
        "name": "start postgres",
        "command": f"bash -lc {shlex.quote(command)}",
        "cwd": "app",
        "timeout_seconds": 60,
    }
