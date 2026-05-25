from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from daytona_demo import repo_demo_repair_loop
from daytona_demo import router as daytona_router
from daytona_demo.hobbes_recipe import (
    HOBBES_RECIPE_DEMO_ORGANIZATION_ID,
    build_hobbes_customer_demo_recipe,
    build_hobbes_recipe_launch_plan,
)
from daytona_demo.customer_recipe_registry import (
    CustomerDemoRecipeNotFoundError,
    get_customer_demo_recipe,
    list_customer_demo_recipe_ids,
)
from daytona_demo.repo_demo import (
    DEFAULT_DATABASE_URL,
    build_daytona_launch_plan,
    load_or_infer_hobbes_config,
    load_or_infer_hobbes_config_from_files,
    parse_hobbes_config_ts,
)


def _repo_demo_recipe_response_payload(
    *,
    metadata: dict | None = None,
    status: str = "draft",
) -> dict:
    return {
        "id": "recipe-123",
        "organization_id": "org-123",
        "created_by_user_id": "user-123",
        "name": "Demo Recipe",
        "repo_provider": "github",
        "repo_url": "https://github.com/acme/demo.git",
        "repo_full_name": "acme/demo",
        "github_installation_id": "install-123",
        "github_repository_id": "repo-123",
        "branch": "main",
        "root_dir": None,
        "package_manager": "npm",
        "config": {"services": {"frontend": {"command": "npm run dev", "port": 5173}}},
        "env_template": {},
        "demo": {},
        "metadata": metadata or {},
        "status": status,
        "last_verified_at": None,
        "verified_commit_sha": None,
        "verified_branch": None,
        "last_sandbox_id": None,
        "last_preview_url": None,
        "last_launch_metadata": None,
        "last_error": None,
        "created_at": None,
        "updated_at": None,
    }


def test_parse_hobbes_config_ts_accepts_documented_shape() -> None:
    parsed = parse_hobbes_config_ts(
        """
        export default {
          services: {
            frontend: {
              command: "npm run dev",
              port: 3000,
              cwd: "apps/web",
            },
            backend: {
              command: 'npm run dev',
              port: 8000,
              cwd: "apps/api",
            },
          },
          database: {
            type: "postgres",
            envVar: "DATABASE_URL",
            migrate: "npx prisma migrate deploy",
            seed: "npm run seed:demo",
          },
          env: {
            HOBBES_SANDBOX: "true",
            NODE_ENV: "development",
          },
          demo: {
            loginUrl: "http://localhost:3000/login",
            credentials: {
              email: "demo@hobbes.local",
              password: "password",
            },
          },
        }
        """
    )

    assert parsed["services"]["frontend"]["cwd"] == "apps/web"
    assert parsed["services"]["backend"]["command"] == "npm run dev"
    assert parsed["database"]["envVar"] == "DATABASE_URL"
    assert parsed["demo"]["credentials"]["email"] == "demo@hobbes.local"


def test_parse_hobbes_config_ts_decodes_escape_sequences_in_single_quoted_strings() -> None:
    parsed = parse_hobbes_config_ts(
        "export default { env: { GREETING: 'hello\\nworld', QUOTE: 'it\\'s ok' } }"
    )

    assert parsed["env"]["GREETING"] == "hello\nworld"
    assert parsed["env"]["QUOTE"] == "it's ok"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("metadata", "recipe_status", "expected_phase", "expected_next_action", "expected_actions"),
    [
        (
            {
                "code_indexing": {
                    "job_id": "job-123",
                    "status": "complete",
                    "repo_index_id": "index-123",
                }
            },
            "draft",
            "index_complete",
            "generate_candidate",
            {"can_generate_candidate": True, "can_verify_candidate": False},
        ),
        (
            {
                "code_indexing": {"status": "complete", "repo_index_id": "index-123"},
                "recipe_candidate": {"id": "candidate-123", "repo_index_id": "index-123"},
                "sandbox_verification": {
                    "status": "failed",
                    "candidate_id": "candidate-123",
                    "sandbox_run_id": "run-123",
                },
            },
            "draft",
            "verification_failed",
            "request_candidate_repair",
            {"can_request_repair": True, "can_promote": False},
        ),
        (
            {
                "recipe_generation": {
                    "status": "candidate_repaired_ready_for_verification",
                    "stage": "candidate_repaired",
                },
                "recipe_candidate": {
                    "id": "candidate-repaired",
                    "repo_index_id": "index-123",
                    "source": "codebase_agent_repair",
                    "repair": {"attempt_id": "repair-123"},
                },
                "sandbox_verification": {
                    "status": "not_started",
                    "candidate_id": "candidate-repaired",
                },
                "repair_attempts": [{"id": "repair-123", "status": "repaired"}],
            },
            "draft",
            "repaired_candidate_ready",
            "review_repaired_candidate",
            {"can_review_candidate": True, "can_verify_candidate": False},
        ),
        (
            {
                "recipe_generation": {
                    "status": "candidate_repaired_ready_for_verification",
                    "stage": "candidate_repaired",
                },
                "recipe_candidate": {
                    "id": "candidate-repaired",
                    "repo_index_id": "index-123",
                    "source": "codebase_agent_repair",
                    "repair": {"attempt_id": "repair-123"},
                },
                "sandbox_verification": {
                    "status": "not_started",
                    "candidate_id": "candidate-repaired",
                },
                "repair_attempts": [{"id": "repair-123", "status": "repaired"}],
                "candidate_reviews": [
                    {
                        "id": "review-123",
                        "candidate_id": "candidate-repaired",
                        "decision": "approved",
                    }
                ],
            },
            "draft",
            "repaired_candidate_ready",
            "verify_repaired_candidate",
            {"can_verify_candidate": True, "can_request_repair": False},
        ),
        (
            {
                "recipe_generation": {
                    "status": "candidate_repaired_ready_for_verification",
                    "stage": "candidate_repaired",
                },
                "recipe_candidate": {
                    "id": "candidate-repaired",
                    "repo_index_id": "index-123",
                    "source": "codebase_agent_repair",
                    "repair": {"attempt_id": "repair-123"},
                },
                "sandbox_verification": {
                    "status": "not_started",
                    "candidate_id": "candidate-repaired",
                },
                "repair_attempts": [{"id": "repair-123", "status": "repaired"}],
                "candidate_reviews": [
                    {
                        "id": "review-123",
                        "candidate_id": "candidate-repaired",
                        "decision": "needs_changes",
                    }
                ],
            },
            "draft",
            "repaired_candidate_ready",
            "review_repair_result",
            {"can_verify_candidate": False, "can_review_candidate": True},
        ),
        (
            {
                "recipe_candidate": {"id": "candidate-123", "repo_index_id": "index-123"},
                "sandbox_verification": {
                    "status": "failed",
                    "candidate_id": "candidate-123",
                    "sandbox_run_id": "run-123",
                },
                "repair_loop": {
                    "id": "loop-123",
                    "status": "running",
                    "stage": "candidate_repaired",
                    "current_candidate_id": "candidate-123",
                },
            },
            "draft",
            "repair_loop_running",
            "wait_for_repair_loop",
            {"can_request_repair": False, "can_promote": False},
        ),
        (
            {
                "recipe_candidate": {"id": "candidate-123", "repo_index_id": "index-123"},
                "sandbox_verification": {
                    "status": "failed",
                    "candidate_id": "candidate-123",
                    "sandbox_run_id": "run-123",
                },
                "repair_loop": {
                    "id": "loop-123",
                    "status": "max_attempts_reached",
                    "stage": "repair_loop_stopped",
                    "current_candidate_id": "candidate-123",
                },
            },
            "draft",
            "repair_loop_blocked",
            "review_repair_result",
            {"can_request_repair": False, "can_review_candidate": True},
        ),
        (
            {
                "recipe_generation": {"status": "verified", "stage": "candidate_promoted"},
                "recipe_candidate": {"id": "candidate-123", "repo_index_id": "index-123"},
                "sandbox_verification": {
                    "status": "passed",
                    "candidate_id": "candidate-123",
                    "sandbox_run_id": "run-123",
                },
            },
            "verified",
            "promoted",
            "launch_verified_demo",
            {"can_launch": True, "can_promote": False},
        ),
    ],
)
def test_repo_demo_recipe_response_computes_workflow_state(
    metadata,
    recipe_status,
    expected_phase,
    expected_next_action,
    expected_actions,
) -> None:
    class FakeRecipe:
        def to_dict(self):
            return _repo_demo_recipe_response_payload(
                metadata=metadata,
                status=recipe_status,
            )

    response = daytona_router._recipe_to_response(FakeRecipe())
    workflow_state = response.metadata["workflow_state"]

    assert workflow_state["phase"] == expected_phase
    assert workflow_state["next_action"] == expected_next_action
    assert workflow_state["ids"]["candidate_id"] == metadata.get("recipe_candidate", {}).get("id")
    for action, expected_value in expected_actions.items():
        assert workflow_state["actions"][action] is expected_value
    assert "workflow_state" not in metadata


def test_parse_hobbes_config_ts_does_not_split_double_quoted_strings_with_apostrophes() -> None:
    parsed = parse_hobbes_config_ts(
        """
        export default {
          services: {
            backend: {
              command: "echo it's working",
              port: 8000,
            },
          },
          name: 'demo',
        }
        """
    )

    assert parsed["services"]["backend"]["command"] == "echo it's working"
    assert parsed["name"] == "demo"


def test_parse_hobbes_config_ts_preserves_strings_containing_key_like_patterns() -> None:
    parsed = parse_hobbes_config_ts(
        """
        export default {
          env: {
            CMD: "run, seed: go",
            URL: 'https://example.com/path?foo=1, bar: 2',
          },
          services: {
            backend: {
              command: "npm run migrate, seed: deploy",
              port: 8000,
            },
          },
        }
        """
    )

    assert parsed["env"]["CMD"] == "run, seed: go"
    assert parsed["env"]["URL"] == "https://example.com/path?foo=1, bar: 2"
    assert parsed["services"]["backend"]["command"] == "npm run migrate, seed: deploy"


def test_load_or_infer_hobbes_config_detects_next_backend_prisma_monorepo(tmp_path) -> None:
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    web_dir = tmp_path / "apps" / "web"
    api_dir = tmp_path / "apps" / "api"
    (web_dir).mkdir(parents=True)
    (api_dir / "prisma").mkdir(parents=True)
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "demo", "workspaces": ["apps/*"]}),
        encoding="utf-8",
    )
    (web_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "web",
                "scripts": {"dev": "next dev"},
                "dependencies": {"next": "15.0.0", "react": "19.0.0"},
            }
        ),
        encoding="utf-8",
    )
    (api_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "api",
                "scripts": {"dev": "tsx src/index.ts", "seed:demo": "tsx seed.ts"},
                "dependencies": {"express": "5.0.0", "prisma": "6.0.0"},
            }
        ),
        encoding="utf-8",
    )
    (api_dir / "prisma" / "schema.prisma").write_text(
        "datasource db { provider = \"postgresql\" url = env(\"DATABASE_URL\") }\n",
        encoding="utf-8",
    )

    analysis = load_or_infer_hobbes_config(tmp_path)

    assert analysis["source"] == "inferred"
    assert analysis["detected"]["package_manager"] == "pnpm"
    assert analysis["config"]["services"]["frontend"]["cwd"] == "apps/web"
    assert analysis["config"]["services"]["backend"]["cwd"] == "apps/api"
    assert analysis["config"]["database"]["migrate"] == "pnpm exec prisma migrate deploy"
    assert analysis["config"]["database"]["seed"] == "pnpm run seed:demo"


def test_load_or_infer_hobbes_config_from_files_detects_client_server_repo() -> None:
    analysis = load_or_infer_hobbes_config_from_files(
        {
            "package-lock.json": "{}",
            "client/package.json": json.dumps(
                {
                    "scripts": {"start": "vite"},
                    "dependencies": {"react": "18.2.0", "vite": "5.0.0"},
                }
            ),
            "server/package.json": json.dumps(
                {
                    "scripts": {"dev": "nodemon", "start": "node index.js"},
                    "dependencies": {"express": "4.18.0", "pg": "8.0.0"},
                }
            ),
        }
    )

    assert analysis["source"] == "inferred"
    assert analysis["detected"]["package_manager"] == "npm"
    assert analysis["config"]["services"]["frontend"]["cwd"] == "client"
    assert analysis["config"]["services"]["frontend"]["command"] == "npm run start"
    assert analysis["config"]["services"]["backend"]["cwd"] == "server"
    assert analysis["config"]["services"]["backend"]["command"] == "npm run dev"


def test_build_daytona_launch_plan_adds_postgres_migrate_seed_and_preview() -> None:
    config = {
        "services": {
            "frontend": {
                "command": "npm run dev",
                "port": 3000,
                "cwd": "apps/web",
            },
            "backend": {
                "command": "npm run dev",
                "port": 8000,
                "cwd": "apps/api",
            },
        },
        "database": {
            "type": "postgres",
            "envVar": "DATABASE_URL",
            "migrate": "npx prisma migrate deploy",
            "seed": "npm run seed:demo",
        },
        "env": {"FEATURE_FLAG": "demo"},
        "demo": {
            "loginUrl": "http://localhost:3000/login",
            "credentials": {"email": "demo@hobbes.local", "password": "password"},
        },
    }

    plan = build_daytona_launch_plan(
        organization_id="org-123",
        repo_url="https://github.com/acme/demo.git",
        branch="main",
        config=config,
    )

    assert plan["repositories"][0]["path"] == "app"
    assert plan["env_vars"]["DATABASE_URL"] == DEFAULT_DATABASE_URL
    assert plan["env_vars"]["FEATURE_FLAG"] == "demo"
    assert plan["env_vars"]["VITE_API_URL"] == "/api"
    assert plan["env_vars"]["NEXT_PUBLIC_API_URL"] == "/api"
    assert [step["name"] for step in plan["setup_steps"]] == [
        "configure frontend api routing",
        "install dependencies",
        "provision postgres",
        "database migrate",
        "database seed",
    ]
    assert "localhost" in plan["setup_steps"][0]["command"]
    assert '"/api"' in plan["setup_steps"][0]["command"]
    assert plan["setup_steps"][0]["cwd"] == "app/apps/web"
    assert "pipefail\\nservice" not in plan["setup_steps"][2]["command"]
    assert "service postgresql start" in plan["setup_steps"][2]["command"]
    assert plan["setup_steps"][3]["cwd"] == "app/apps/api"
    assert plan["setup_steps"][3]["agent_remediation"] is True
    assert plan["services"][0]["name"] == "frontend"
    assert plan["services"][0]["preview"] is True
    assert plan["services"][0]["primary"] is True
    assert plan["services"][1]["preview"] is False
    assert plan["demo"]["credentials"]["password"] == "password"


def test_build_hobbes_recipe_launch_plan_wires_backend_frontend_and_postgres() -> None:
    plan = build_hobbes_recipe_launch_plan(
        organization_id="org-123",
        github_token="github_pat_test",
        backend_branch="daytona_experiments",
        frontend_branch="main",
    )

    assert [repo["name"] for repo in plan["repositories"]] == ["backend", "frontend"]
    assert plan["repositories"][0]["path"] == "backend"
    assert plan["repositories"][1]["path"] == "frontend"
    assert plan["repositories"][0]["auth"]["type"] == "github_token"
    assert plan["env_vars"]["SUPABASE_DB_HOST"] == "127.0.0.1"
    assert plan["env_vars"]["DEMO_AUTH_BYPASS"] == "true"
    assert plan["env_vars"]["VITE_API_BASE_URL"] == "__HOBBES_SAME_ORIGIN__"
    assert plan["env_vars"]["VITE_DEMO_AUTH_BYPASS"] == "true"
    assert plan["env_vars"]["VITE_DEMO_ORGANIZATION_ID"] == HOBBES_RECIPE_DEMO_ORGANIZATION_ID
    assert plan["resources"] == {"cpu": 4, "memory": 8, "disk": 10}
    assert {overlay["path"] for overlay in plan["file_overlays"]} == {
        "backend/backend/auth/services.py",
        "backend/backend/auth/supabase_auth.py",
        "backend/backend/daytona_demo/customer_recipe.py",
        "backend/backend/daytona_demo/customer_recipe_registry.py",
        "backend/backend/daytona_demo/hobbes_recipe.py",
        "backend/backend/daytona_demo/repo_demo.py",
        "backend/backend/daytona_demo/service.py",
        "backend/backend/db/postgres/postgres_database.py",
        "backend/backend/demo/__init__.py",
        "backend/backend/demo/config.py",
        "backend/backend/demo/router.py",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-01.svg",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-02.svg",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-03.svg",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-04.svg",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-05.svg",
        "backend/backend/demo_assets/decks/hobbes-sales-deck-01212026/slide-06.svg",
        "backend/backend/demo_assets/product/crm-migration-checklist.md",
        "backend/backend/demo_assets/product/hobbes-demo-workspace-tour.md",
        "backend/backend/demo_assets/sales/pricing-packaging-one-pager.md",
        "backend/backend/demo_assets/security/data-retention-faq.md",
        "backend/backend/demo_assets/security/soc2-security-packet.md",
        "backend/backend/demo_assets/thumbnails/hobbes-session-thumb.svg",
        "backend/backend/demo_assets/videos/hobbes-demo-workspace-tour.mp4",
        "backend/backend/main.py",
        "backend/backend/organizations/schemas.py",
        "backend/backend/prompt_versions/router.py",
        "backend/backend/scripts/seed_database.py",
        "backend/backend/widget/daytona_launch.py",
        "backend/backend/widget/gemini_live_prompts.py",
    }
    assert "demo@hihobbes.com" in next(
        overlay["content"]
        for overlay in plan["file_overlays"]
        if overlay["path"] == "backend/backend/scripts/seed_database.py"
    )
    assert [step["name"] for step in plan["setup_steps"]] == [
        "install backend",
        "install frontend",
        "configure frontend backend proxy",
        "configure frontend demo auth bypass",
        "prewarm frontend dependencies",
        "provision postgres",
        "migrate database",
        "seed demo data",
    ]
    assert "astral.sh/uv/install.sh" in plan["setup_steps"][0]["command"]
    assert "UV_INSTALL_DIR=/usr/local/bin" in plan["setup_steps"][0]["command"]
    assert ".venv/bin/python -m compileall -q ." in plan["setup_steps"][0]["command"]
    assert plan["setup_steps"][6]["command"].startswith(".venv/bin/python -c ")
    assert plan["setup_steps"][7]["command"] == ".venv/bin/python -m scripts.seed_database"
    assert plan["services"][0]["command"].startswith(".venv/bin/python -m uvicorn ")
    assert "vite.config.ts" in plan["setup_steps"][2]["command"]
    assert "npx vite optimize --force" == plan["setup_steps"][4]["command"]
    assert "apt-get install" in plan["setup_steps"][5]["command"]
    assert [step["name"] for step in plan["snapshot_setup_steps"]] == ["start postgres"]
    assert "pg_isready" in plan["snapshot_setup_steps"][0]["command"]
    assert plan["services"][0]["name"] == "backend"
    assert plan["services"][0]["readiness_path"] == "/health"
    assert plan["services"][0]["preview"] is False
    assert plan["services"][1]["name"] == "frontend"
    assert "--strictPort" in plan["services"][1]["command"]
    assert plan["services"][1]["readiness_path"] == "/"
    assert plan["services"][1]["preview"] is True
    assert plan["services"][1]["primary"] is True
    assert plan["demo"]["credentials"] == {
        "email": "demo@hihobbes.com",
        "password": "demo",
    }


def test_hobbes_customer_demo_recipe_captures_demo_contract() -> None:
    recipe = build_hobbes_customer_demo_recipe()

    assert recipe.id == "hobbes"
    assert recipe.status == "active"
    assert recipe.organization_id == HOBBES_RECIPE_DEMO_ORGANIZATION_ID
    assert [repo.name for repo in recipe.repositories] == ["backend", "frontend"]
    assert recipe.repositories[0].repo_url == "https://github.com/HiHobbes/hobbesBackend.git"
    assert recipe.repositories[1].repo_url == "https://github.com/HiHobbes/hobbesPlatform.git"
    assert recipe.repositories[0].branch == "daytona_experiments"
    assert recipe.repositories[1].branch == "main"
    assert recipe.env_vars["HOBBES_SANDBOX"] == "true"
    assert recipe.env_vars["VITE_DEMO_ORGANIZATION_ID"] == HOBBES_RECIPE_DEMO_ORGANIZATION_ID
    assert recipe.resources.model_dump() == {"cpu": 4, "memory": 8, "disk": 10}
    assert [step.name for step in recipe.setup_steps] == [
        "install backend",
        "install frontend",
        "configure frontend backend proxy",
        "configure frontend demo auth bypass",
        "prewarm frontend dependencies",
        "provision postgres",
        "migrate database",
        "seed demo data",
    ]
    assert [service.name for service in recipe.services] == ["backend", "frontend"]
    assert recipe.services[0].readiness_path == "/health"
    assert recipe.services[1].primary is True
    assert recipe.snapshot.prepared_snapshot_id_env == "DAYTONA_HOBBES_SNAPSHOT_ID"
    assert recipe.demo.credentials == {
        "email": "demo@hihobbes.com",
        "password": "demo",
    }
    assert "/analytics/sessions" in recipe.demo.routes
    assert "demo_assets/videos/hobbes-demo-workspace-tour.mp4" in recipe.demo.assets
    assert "/api/widget/daytona/hobbes/launch" in recipe.widget.launch_paths
    assert "/sandbox/ramp" in recipe.widget.sandbox_routes
    assert "startup finance evaluation" in recipe.agent.demo_tracks
    assert "setup_commands" in recipe.approvals


def test_customer_demo_recipe_registry_resolves_hobbes() -> None:
    recipe = get_customer_demo_recipe(
        "hobbes",
        backend_branch="registry-backend",
        frontend_branch="registry-frontend",
    )

    assert list_customer_demo_recipe_ids() == ("hobbes",)
    assert recipe.id == "hobbes"
    assert recipe.repositories[0].branch == "registry-backend"
    assert recipe.repositories[1].branch == "registry-frontend"
    assert recipe.demo.credentials["email"] == "demo@hihobbes.com"


def test_customer_demo_recipe_registry_rejects_unknown_recipe() -> None:
    with pytest.raises(CustomerDemoRecipeNotFoundError) as exc_info:
        get_customer_demo_recipe("acme")

    assert "Unknown customer demo recipe 'acme'" in str(exc_info.value)
    assert "Registered recipes: hobbes" in str(exc_info.value)


def test_build_hobbes_recipe_launch_plan_passes_ask_hobbes_runtime_secrets(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("CLAUDE_ORG_ASK_MODEL", "claude-test-model")

    plan = build_hobbes_recipe_launch_plan(organization_id="org-123")
    backend_env_file = next(
        env_file
        for env_file in plan["env_files"]
        if env_file["path"] == "backend/backend/.env"
    )

    assert plan["env_vars"]["ANTHROPIC_API_KEY"] == "test-anthropic-key"
    assert plan["env_vars"]["CLAUDE_ORG_ASK_MODEL"] == "claude-test-model"
    assert backend_env_file["variables"]["ANTHROPIC_API_KEY"] == "test-anthropic-key"
    assert backend_env_file["variables"]["CLAUDE_ORG_ASK_MODEL"] == "claude-test-model"
    assert plan["services"][0]["env_vars"]["ANTHROPIC_API_KEY"] == "test-anthropic-key"


def test_build_daytona_launch_plan_normalizes_localhost_api_envs() -> None:
    plan = build_daytona_launch_plan(
        organization_id="org-123",
        repo_url="https://github.com/acme/demo.git",
        config={
            "services": {
                "frontend": {
                    "command": "npm run dev",
                    "port": 3000,
                    "cwd": "client",
                },
                "backend": {
                    "command": "npm run dev",
                    "port": 9000,
                    "cwd": "server",
                },
            },
            "env": {
                "VITE_API_URL": "http://localhost:9000/api",
                "NEXT_PUBLIC_API_URL": "https://api.example.com",
            },
        },
    )

    assert plan["env_vars"]["VITE_API_URL"] == "/api"
    assert plan["env_vars"]["NEXT_PUBLIC_API_URL"] == "https://api.example.com"
    assert plan["setup_steps"][0]["name"] == "configure frontend api routing"
    assert "127.0.0.1:${backendPort}" in plan["setup_steps"][0]["command"]
    assert (
        plan["setup_steps"][0]["command"].index("patchLocalhostApiReferences(changed);")
        < plan["setup_steps"][0]["command"].index("patchViteConfig(changed);")
    )


@pytest.mark.unit
def test_repo_demo_local_path_analysis_requires_dev_bypass(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/analyze",
        json={
            "local_repo_path": str(tmp_path),
        },
    )

    assert response.status_code in {401, 403}


@pytest.mark.unit
def test_repo_demo_launch_endpoint_uses_existing_daytona_service(monkeypatch) -> None:
    captured: dict = {}

    async def fake_launch_from_config(**kwargs):
        captured.update(kwargs)
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-repo-demo",
            name="hobbes-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={},
        )
        preview = SimpleNamespace(
            url="https://preview.example.com",
            expires_in_seconds=3600,
            service_name="frontend",
            port=3000,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/launch",
        json={
            "organization_id": "org-123",
            "repo_url": "https://github.com/acme/demo.git",
            "config": {
                "services": {
                    "frontend": {
                        "command": "npm run dev",
                        "port": 3000,
                        "cwd": "apps/web",
                    }
                },
                "database": {
                    "type": "postgres",
                    "envVar": "DATABASE_URL",
                    "migrate": "npx prisma migrate deploy",
                    "seed": "npm run seed:demo",
                },
                "demo": {
                    "loginUrl": "http://localhost:3000/login",
                    "credentials": {
                        "email": "demo@hobbes.local",
                        "password": "password",
                    },
                },
            },
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["sandbox_id"] == "sandbox-repo-demo"
    assert body["preview"]["service_name"] == "frontend"
    assert body["metadata"]["demo"]["credentials"]["email"] == "demo@hobbes.local"
    assert captured["repositories"][0]["repo_url"] == "https://github.com/acme/demo.git"
    assert captured["setup_steps"][1]["name"] == "provision postgres"
    assert captured["services"][0]["cwd"] == "app/apps/web"


@pytest.mark.unit
def test_repo_demo_recipe_create_persists_parsed_config(monkeypatch) -> None:
    captured: dict = {}

    class FakeSession:
        async def commit(self):
            return None

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        def __init__(self, **kwargs):
            self.id = "recipe-123"
            self.organization_id = kwargs["organization_id"]
            self.created_by_user_id = kwargs.get("created_by_user_id")
            self.name = kwargs["name"]
            self.repo_provider = kwargs["repo_provider"]
            self.repo_url = kwargs["repo_url"]
            self.repo_full_name = kwargs.get("repo_full_name")
            self.github_installation_id = kwargs.get("github_installation_id")
            self.github_repository_id = kwargs.get("github_repository_id")
            self.branch = kwargs["branch"]
            self.root_dir = kwargs["root_dir"]
            self.package_manager = kwargs["package_manager"]
            self.config_json = kwargs["config"]
            self.env_template_json = kwargs["env_template"] or {}
            self.demo_json = kwargs["demo"] or {}
            self.metadata_json = kwargs["metadata"] or {}
            self.status = "draft"
            self.last_verified_at = None
            self.verified_commit_sha = None
            self.verified_branch = None
            self.last_sandbox_id = None
            self.last_preview_url = None
            self.last_launch_metadata_json = None
            self.last_error = None
            self.created_at = None
            self.updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def create_recipe(self, **kwargs):
            captured.update(kwargs)
            return FakeRecipe(**kwargs)

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes",
        json={
            "organization_id": "org-123",
            "name": "PERN Store",
            "repo_full_name": "dhatGuy/PERN-Store",
            "github_installation_id": "123",
            "github_repository_id": "456",
            "repo_url": "https://github.com/dhatGuy/PERN-Store.git",
            "config_content": """
                export default {
                  services: {
                    frontend: { command: "npm start", port: 3000, cwd: "client" }
                  }
                }
            """,
            "env_template": {"HOBBES_SANDBOX": "true"},
        },
    )

    assert response.status_code == 201
    assert response.json()["status"] == "draft"
    assert captured["config"]["services"]["frontend"]["cwd"] == "client"
    assert captured["env_template"]["HOBBES_SANDBOX"] == "true"
    assert captured["repo_full_name"] == "dhatGuy/PERN-Store"
    assert captured["github_repository_id"] == "456"


@pytest.mark.unit
def test_repo_demo_github_repository_listing(monkeypatch) -> None:
    class FakeSession:
        pass

    async def fake_get_session():
        yield FakeSession()

    class FakeInstallationRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return SimpleNamespace(installation_id=kwargs["installation_id"])

    async def fake_list_installation_repositories(installation_id, *, page, per_page):
        return {
            "total_count": 1,
            "repositories": [
                {
                    "id": "456",
                    "full_name": "acme/demo",
                    "name": "demo",
                    "owner": "acme",
                    "private": True,
                    "default_branch": "main",
                    "html_url": "https://github.com/acme/demo",
                    "clone_url": "https://github.com/acme/demo.git",
                    "updated_at": "2026-04-28T22:00:00Z",
                }
            ],
        }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(
        daytona_router.github_app_service,
        "list_installation_repositories",
        fake_list_installation_repositories,
    )
    monkeypatch.setattr(daytona_router, "DaytonaGithubInstallationRepository", FakeInstallationRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/repo-demo/github/installations/789/repositories",
        params={"organization_id": "org-123", "page": 2, "per_page": 50},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["installation_id"] == "789"
    assert payload["total_count"] == 1
    assert payload["repositories"][0]["full_name"] == "acme/demo"


@pytest.mark.unit
def test_repo_demo_recipe_index_submits_code_indexing_job(monkeypatch) -> None:
    captured: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "PERN Store"
        repo_provider = "github"
        repo_url = "https://github.com/dhatGuy/PERN-Store.git"
        repo_full_name = "dhatGuy/PERN-Store"
        github_installation_id = "123"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {"frontend": {"command": "npm start", "port": 3000}}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {}
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            if session.commits:
                raise AssertionError("recipe should be serialized before commit")
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            captured["lookup"] = kwargs
            return recipe

    class FakeCodeIndexingClient:
        async def create_repo_index_job(self, **kwargs):
            captured["index_job"] = kwargs
            return {
                "id": "job-123",
                "status": "queued",
                "repo_index_id": None,
                "repo_url": kwargs["repo_url"],
            }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/index",
        json={
            "organization_id": "org-123",
            "metadata": {"customer_key": "acme"},
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["indexing_job"]["id"] == "job-123"
    assert payload["recipe"]["metadata"]["code_indexing"]["job_id"] == "job-123"
    assert captured["lookup"] == {"recipe_id": "recipe-123", "organization_id": "org-123"}
    assert captured["index_job"]["repo_url"] == "https://github.com/dhatGuy/PERN-Store.git"
    assert captured["index_job"]["provider"] == "github"
    assert captured["index_job"]["default_branch"] == "main"
    assert captured["index_job"]["installation_id"] == "123"
    assert captured["index_job"]["target_ref"] == "main"
    assert captured["index_job"]["trigger"] == "repo_demo_recipe"
    assert captured["index_job"]["metadata"]["organization_id"] == "org-123"
    assert captured["index_job"]["metadata"]["github_repository_id"] == "456"
    assert captured["index_job"]["metadata"]["customer_key"] == "acme"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_index_reports_unconfigured_code_indexing(monkeypatch) -> None:
    class FakeSession:
        async def commit(self):
            raise AssertionError("commit should not be called")

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        repo_url = "https://github.com/acme/demo.git"
        branch = None
        repo_provider = "github"
        repo_full_name = "acme/demo"
        github_installation_id = None
        github_repository_id = None
        root_dir = None
        metadata_json = {}

        def to_dict(self):
            raise AssertionError("response should not serialize recipe on failure")

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return FakeRecipe()

    class FakeCodeIndexingClient:
        async def create_repo_index_job(self, **kwargs):
            raise daytona_router.CodeIndexingClientNotConfigured(
                "CODE_INDEXING_API_BASE_URL is not configured."
            )

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/index",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "CODE_INDEXING_API_BASE_URL is not configured."


@pytest.mark.unit
def test_repo_demo_recipe_index_status_fetches_job_and_updates_metadata(monkeypatch) -> None:
    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "code_indexing": {
                "job_id": "job-123",
                "status": "queued",
                "submitted_at": "2026-05-15T00:00:00+00:00",
                "completed_at": "2026-05-15T00:00:30+00:00",
                "error_code": "RuntimeError",
                "error_message": "stale failed attempt",
            }
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            if session.commits:
                raise AssertionError("recipe should be serialized before commit")
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            assert kwargs == {"recipe_id": "recipe-123", "organization_id": "org-123"}
            return recipe

    class FakeCodeIndexingClient:
        async def get_repo_index_job(self, job_id):
            assert job_id == "job-123"
            return {
                "id": "job-123",
                "status": "complete",
                "repo_index_id": "index-123",
                "completed_at": "2026-05-15T00:01:00+00:00",
                "metrics": {"file_count": 3, "chunk_count": 3},
            }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/index",
        params={"organization_id": "org-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["indexing_job"]["status"] == "complete"
    code_indexing = payload["recipe"]["metadata"]["code_indexing"]
    assert code_indexing["job_id"] == "job-123"
    assert code_indexing["status"] == "complete"
    assert code_indexing["repo_index_id"] == "index-123"
    assert code_indexing["completed_at"] == "2026-05-15T00:01:00+00:00"
    assert "error_code" not in code_indexing
    assert "error_message" not in code_indexing
    assert "last_checked_at" in code_indexing
    recipe_generation = payload["recipe"]["metadata"]["recipe_generation"]
    assert recipe_generation["mode"] == "candidate_after_index"
    assert recipe_generation["status"] == "ready_for_recipe_candidate"
    assert recipe_generation["stage"] == "index_complete"
    assert recipe_generation["repo_index_id"] == "index-123"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_candidate_generates_handoff_without_promoting_config(monkeypatch) -> None:
    captured: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {"frontend": {"command": "npm start", "port": 3000}}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "code_indexing": {
                "job_id": "job-123",
                "status": "complete",
                "repo_index_id": "index-123",
                "completed_at": "2026-05-15T00:01:00+00:00",
            },
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "ready_for_recipe_candidate",
                "stage": "index_complete",
                "candidate_status": "not_started",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            if session.commits:
                raise AssertionError("recipe should be serialized before commit")
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            assert kwargs == {"recipe_id": "recipe-123", "organization_id": "org-123"}
            return recipe

    class FakeCodeIndexingClient:
        async def create_recipe_candidate(self, **kwargs):
            captured["candidate_request"] = kwargs
            return {
                "repo_index_id": "index-123",
                "repo_url": "https://github.com/acme/demo.git",
                "commit_sha": "abc123",
                "branch": "main",
                "candidate_source": "openai_recipe_agent",
                "model": "gpt-5.4",
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "candidate": {
                    "status": "ok",
                    "package_manager": "pnpm",
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "pnpm run dev -- --host 0.0.0.0 --port 5173 --strictPort",
                                "port": 5173,
                                "cwd": "apps/web",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": "/api"},
                    "demo": {"loginUrl": "http://localhost:5173/login"},
                    "warnings": [],
                    "evidence": [{"path": "apps/web/package.json", "reason": "dev script"}],
                    "confidence": 0.82,
                },
                "evidence_summary": {"file_count": 10},
            }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate",
        json={"organization_id": "org-123", "metadata": {"customer_key": "acme"}},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipe"]["config"] == {
        "services": {"frontend": {"command": "npm start", "port": 3000}}
    }
    assert payload["recipe_candidate"]["status"] == "generated"
    assert payload["recipe_candidate"]["candidate"]["package_manager"] == "pnpm"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == "candidate_ready_for_verification"
    assert payload["recipe"]["metadata"]["recipe_generation"]["candidate_status"] == "generated"
    assert payload["recipe"]["metadata"]["sandbox_verification"]["status"] == "not_started"
    assert payload["recipe"]["metadata"]["sandbox_verification"]["input_contract"]["config_path"] == (
        "metadata.recipe_candidate.candidate.config"
    )
    assert captured["candidate_request"]["repo_index_id"] == "index-123"
    assert captured["candidate_request"]["metadata"]["recipe_id"] == "recipe-123"
    assert captured["candidate_request"]["metadata"]["customer_key"] == "acme"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_candidate_requires_completed_index(monkeypatch) -> None:
    class FakeSession:
        async def commit(self):
            raise AssertionError("commit should not be called")

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        metadata_json = {"code_indexing": {"job_id": "job-123", "status": "queued"}}

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return FakeRecipe()

    class FakeCodeIndexingClient:
        def __init__(self):
            raise AssertionError("code indexing client should not be constructed")

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Code indexing must be complete before generating a recipe candidate."
    )


@pytest.mark.unit
def test_repo_demo_recipe_candidate_verify_launches_candidate_without_promoting(monkeypatch) -> None:
    captured_launch: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {"frontend": {"command": "npm start", "port": 3000}}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-123",
                "repo_index_id": "index-123",
                "branch": "main",
                "candidate": {
                    "status": "ok",
                    "package_manager": "pnpm",
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "pnpm run dev -- --host 0.0.0.0 --port 5173 --strictPort",
                                "port": 5173,
                                "cwd": "apps/web",
                            }
                        },
                        "env": {"NODE_ENV": "development"},
                    },
                    "env_template": {"VITE_API_URL": "/api"},
                    "demo": {"loginUrl": "http://localhost:5173/login"},
                    "evidence": [{"path": "apps/web/package.json", "reason": "dev script"}],
                },
            },
            "sandbox_verification": {"status": "not_started"},
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "candidate_ready_for_verification",
                "candidate_id": "candidate-123",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    class FakeSandboxRun:
        def __init__(self, **kwargs):
            self.id = "run-123"
            self.organization_id = kwargs["organization_id"]
            self.recipe_id = kwargs["recipe_id"]
            self.created_by_user_id = kwargs.get("created_by_user_id")
            self.run_type = kwargs["run_type"]
            self.status = kwargs["status"]
            self.candidate_id = kwargs.get("candidate_id")
            self.repo_index_id = kwargs.get("repo_index_id")
            self.repo_url = kwargs.get("repo_url")
            self.sandbox_id = None
            self.daytona_region = None
            self.preview_url = None
            self.preview_urls_json = []
            self.launch_plan_json = kwargs.get("launch_plan") or {}
            self.checks_json = []
            self.failure_bundle_json = None
            self.metadata_json = kwargs.get("metadata") or {}
            self.started_at = kwargs.get("started_at")
            self.completed_at = None
            self.expires_at = kwargs.get("expires_at")
            self.created_at = None
            self.updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "recipe_id": self.recipe_id,
                "created_by_user_id": self.created_by_user_id,
                "run_type": self.run_type,
                "status": self.status,
                "candidate_id": self.candidate_id,
                "repo_index_id": self.repo_index_id,
                "repo_url": self.repo_url,
                "sandbox_id": self.sandbox_id,
                "daytona_region": self.daytona_region,
                "preview_url": self.preview_url,
                "preview_urls": self.preview_urls_json,
                "launch_plan": self.launch_plan_json,
                "checks": self.checks_json,
                "failure_bundle": self.failure_bundle_json,
                "metadata": self.metadata_json,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
                "expires_at": self.expires_at.isoformat() if self.expires_at else None,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

        async def create_run(self, **kwargs):
            self.run = FakeSandboxRun(**kwargs)
            return self.run

        async def mark_passed(self, run, **kwargs):
            run.status = "passed"
            run.completed_at = kwargs["completed_at"]
            run.sandbox_id = kwargs["sandbox_id"]
            run.preview_url = kwargs["preview_url"]
            run.preview_urls_json = kwargs["preview_urls"]
            run.launch_plan_json = kwargs["launch_plan"]
            run.checks_json = kwargs["checks"]
            run.metadata_json = {**run.metadata_json, **kwargs["metadata"]}
            return run

        async def mark_failed(self, run, **kwargs):
            run.status = "failed"
            run.completed_at = kwargs["completed_at"]
            run.failure_bundle_json = kwargs["failure_bundle"]
            run.metadata_json = {**run.metadata_json, "error": kwargs["error"]}
            return run

    async def fake_launch_recipe_sandbox(**kwargs):
        captured_launch.update(kwargs)
        launched_recipe = kwargs["recipe"]
        captured_launch["candidate_package_manager"] = launched_recipe.package_manager
        captured_launch["candidate_config"] = launched_recipe.config_json
        captured_launch["candidate_env_template"] = launched_recipe.env_template_json
        sandbox = daytona_router.DaytonaSandboxResponse(
            sandbox_id="sandbox-candidate",
            name="candidate-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={"services": [{"name": "frontend"}]},
            preview=daytona_router.DaytonaSandboxPreviewResponse(
                url="https://candidate.example.com",
                expires_in_seconds=3600,
                service_name="frontend",
                port=5173,
            ),
        )
        return sandbox, {
            "repositories": [{"name": "app", "repo_url": launched_recipe.repo_url}],
            "setup_steps": [{"name": "install dependencies"}],
            "services": [{"name": "frontend", "port": 5173}],
            "env_vars": {"NODE_ENV": "development", "VITE_API_URL": "/api"},
            "demo": {"loginUrl": "http://localhost:5173/login"},
        }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)
    monkeypatch.setattr(daytona_router, "_launch_recipe_sandbox", fake_launch_recipe_sandbox)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/verify",
        json={
            "organization_id": "org-123",
            "candidate_id": "candidate-123",
            "async_verification": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipe"]["status"] == "draft"
    assert payload["recipe"]["config"] == {
        "services": {"frontend": {"command": "npm start", "port": 3000}}
    }
    assert payload["sandbox"]["sandbox_id"] == "sandbox-candidate"
    assert payload["sandbox_run"]["id"] == "run-123"
    assert payload["sandbox_run"]["status"] == "passed"
    assert payload["sandbox_run"]["sandbox_id"] == "sandbox-candidate"
    assert payload["sandbox_verification"]["status"] == "passed"
    assert payload["sandbox_verification"]["sandbox_run_id"] == "run-123"
    assert payload["sandbox_verification"]["candidate_id"] == "candidate-123"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == (
        "candidate_verified_pending_promotion"
    )
    assert captured_launch["candidate_package_manager"] == "pnpm"
    assert captured_launch["candidate_config"]["services"]["frontend"]["port"] == 5173
    assert captured_launch["candidate_env_template"]["VITE_API_URL"] == "/api"
    assert session.commits == 2


@pytest.mark.unit
def test_repo_demo_recipe_candidate_verify_queues_async_run(monkeypatch) -> None:
    captured_schedule: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-async"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {"frontend": {"command": "npm start", "port": 3000}}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-async",
                "repo_index_id": "index-123",
                "branch": "main",
                "candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "npm run dev -- --host 0.0.0.0",
                                "port": 5173,
                            }
                        }
                    },
                    "env_template": {},
                    "demo": {},
                },
            },
            "sandbox_verification": {"status": "not_started"},
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "candidate_ready_for_verification",
                "candidate_id": "candidate-async",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": None,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    class FakeSandboxRun:
        id = "run-async"
        organization_id = "org-123"
        recipe_id = "recipe-async"
        created_by_user_id = None
        run_type = "verification"
        status = "queued"
        candidate_id = "candidate-async"
        repo_index_id = "index-123"
        repo_url = "https://github.com/acme/demo.git"
        sandbox_id = None
        daytona_region = None
        preview_url = None
        preview_urls_json = []
        launch_plan_json = {}
        checks_json = []
        failure_bundle_json = None
        metadata_json = {"execution_mode": "async"}
        started_at = None
        completed_at = None
        expires_at = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "recipe_id": self.recipe_id,
                "created_by_user_id": self.created_by_user_id,
                "run_type": self.run_type,
                "status": self.status,
                "candidate_id": self.candidate_id,
                "repo_index_id": self.repo_index_id,
                "repo_url": self.repo_url,
                "sandbox_id": self.sandbox_id,
                "daytona_region": self.daytona_region,
                "preview_url": self.preview_url,
                "preview_urls": self.preview_urls_json,
                "launch_plan": self.launch_plan_json,
                "checks": self.checks_json,
                "failure_bundle": self.failure_bundle_json,
                "metadata": self.metadata_json,
                "started_at": None,
                "completed_at": None,
                "expires_at": None,
                "created_at": None,
                "updated_at": None,
            }

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

        async def create_run(self, **kwargs):
            return FakeSandboxRun()

    def fake_schedule(**kwargs):
        captured_schedule.update(kwargs)

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)
    monkeypatch.setattr(daytona_router, "_schedule_recipe_candidate_verification_run", fake_schedule)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-async/recipe-candidate/verify",
        json={"organization_id": "org-123", "candidate_id": "candidate-async"},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["sandbox"] is None
    assert payload["sandbox_run"]["id"] == "run-async"
    assert payload["sandbox_run"]["status"] == "queued"
    assert payload["sandbox_verification"]["status"] == "queued"
    assert payload["sandbox_verification"]["sandbox_run_id"] == "run-async"
    assert payload["recipe"]["metadata"]["recipe_generation"]["stage"] == (
        "candidate_verification_queued"
    )
    assert captured_schedule["recipe_id"] == "recipe-async"
    assert captured_schedule["organization_id"] == "org-123"
    assert captured_schedule["sandbox_run_id"] == "run-async"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_candidate_repair_bundle_redacts_env_values(monkeypatch) -> None:
    class FakeSession:
        pass

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = "apps/web"
        package_manager = "npm"
        config_json = {}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "code_indexing": {"job_id": "job-123", "repo_index_id": "index-123"},
            "recipe_candidate": {
                "id": "candidate-123",
                "repo_index_id": "index-123",
                "branch": "main",
                "commit_sha": "abc123",
                "generated_at": "2026-05-19T12:00:00+00:00",
                "source": "openai_recipe_agent",
                "model": "gpt-5.4",
                "confidence": 0.99,
                "evidence_summary": {"file_count": 12},
                "candidate": {
                    "status": "ok",
                    "package_manager": "pnpm",
                    "confidence": 0.0,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "pnpm run dev -- --host 0.0.0.0 --port 5173",
                                "port": 5173,
                                "cwd": "apps/web",
                                "env_vars": {"VITE_API_URL": "https://internal.example.com"},
                            }
                        },
                        "env": {"SECRET_TOKEN": "super-secret-value"},
                        "database": {
                            "type": "postgres",
                            "envVar": "DATABASE_URL",
                            "url": "postgres://secret-db-url",
                            "migrate": "pnpm prisma migrate deploy",
                        },
                    },
                    "env_template": {"SECRET_TOKEN": "", "DATABASE_URL": ""},
                    "demo": {"loginUrl": "http://localhost:5173/login"},
                    "warnings": ["missing seed command"],
                    "evidence": [{"path": "apps/web/package.json", "reason": "dev script"}],
                },
            },
            "sandbox_verification": {
                "status": "failed",
                "stage": "candidate_verification_failed",
                "sandbox_run_id": "run-failed",
                "candidate_id": "candidate-123",
                "error": "command failed: missing install step",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": None,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    class FakeSandboxRun:
        id = "run-failed"
        organization_id = "org-123"
        recipe_id = "recipe-123"
        created_by_user_id = None
        run_type = "verification"
        status = "failed"
        candidate_id = "candidate-123"
        repo_index_id = "index-123"
        repo_url = "https://github.com/acme/demo.git"
        sandbox_id = "sandbox-123"
        daytona_region = None
        preview_url = None
        preview_urls_json = []
        launch_plan_json = {
            "setup_steps": [{"name": "install dependencies", "command": "pnpm install"}],
            "services": [{"name": "frontend", "command": "pnpm run dev", "port": 5173}],
            "env_var_keys": ["SECRET_TOKEN"],
        }
        checks_json = []
        failure_bundle_json = None
        metadata_json = {"stage": "candidate_verification_failed"}
        started_at = None
        completed_at = None
        expires_at = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "recipe_id": self.recipe_id,
                "created_by_user_id": self.created_by_user_id,
                "run_type": self.run_type,
                "status": self.status,
                "candidate_id": self.candidate_id,
                "repo_index_id": self.repo_index_id,
                "repo_url": self.repo_url,
                "sandbox_id": self.sandbox_id,
                "daytona_region": self.daytona_region,
                "preview_url": self.preview_url,
                "preview_urls": self.preview_urls_json,
                "launch_plan": self.launch_plan_json,
                "checks": self.checks_json,
                "failure_bundle": self.failure_bundle_json,
                "metadata": self.metadata_json,
                "started_at": None,
                "completed_at": None,
                "expires_at": None,
                "created_at": None,
                "updated_at": None,
            }

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return FakeSandboxRun()

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRecipeRepo)
    monkeypatch.setattr(daytona_router, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/repair-bundle",
        params={"organization_id": "org-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    bundle = payload["repair_bundle"]
    assert bundle["schema_version"] == 1
    assert bundle["repo_context"]["repo_index_id"] == "index-123"
    assert bundle["repo_context"]["index_job_id"] == "job-123"
    assert bundle["candidate"]["confidence"] == 0.0
    assert bundle["candidate"]["config"]["services"]["frontend"]["command"].startswith("pnpm")
    assert bundle["candidate"]["config"]["services"]["frontend"]["env_var_keys"] == ["VITE_API_URL"]
    assert bundle["candidate"]["config"]["env_var_keys"] == ["SECRET_TOKEN"]
    assert bundle["candidate"]["config"]["database"]["url_present"] is True
    assert bundle["execution"]["sandbox_run_id"] == "run-failed"
    assert bundle["execution"]["status"] == "failed"
    assert bundle["execution"]["error"] == "command failed: missing install step"
    assert bundle["expected_agent_output"]["status"] == "repaired|blocked|no_change"
    serialized_bundle = json.dumps(bundle)
    assert "super-secret-value" not in serialized_bundle
    assert "postgres://secret-db-url" not in serialized_bundle
    assert "https://internal.example.com" not in serialized_bundle


@pytest.mark.unit
def test_repo_demo_recipe_candidate_repair_stores_revised_candidate(monkeypatch) -> None:
    captured_agent_request: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

        async def flush(self):
            return None

        async def refresh(self, recipe):
            return None

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "code_indexing": {"job_id": "job-123", "repo_index_id": "index-123"},
            "recipe_candidate": {
                "id": "candidate-old",
                "recipe_id": "recipe-123",
                "repo_index_id": "index-123",
                "repo_url": "https://github.com/acme/demo.git",
                "branch": "main",
                "commit_sha": "abc123",
                "source": "openai_recipe_agent",
                "candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "confidence": 0.5,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "node /tmp/missing.js",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                    "evidence": [{"path": "package.json", "reason": "dev script"}],
                },
                "evidence_summary": {"file_count": 10},
            },
            "sandbox_verification": {
                "status": "failed",
                "stage": "candidate_verification_failed",
                "sandbox_run_id": "run-failed",
                "candidate_id": "candidate-old",
                "error": "missing module",
            },
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "verification_failed",
                "candidate_id": "candidate-old",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": None,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    class FakeSandboxRun:
        id = "run-failed"
        organization_id = "org-123"
        recipe_id = "recipe-123"
        created_by_user_id = None
        run_type = "verification"
        status = "failed"
        candidate_id = "candidate-old"
        repo_index_id = "index-123"
        repo_url = "https://github.com/acme/demo.git"
        sandbox_id = "sandbox-123"
        daytona_region = None
        preview_url = None
        preview_urls_json = []
        launch_plan_json = {}
        checks_json = []
        failure_bundle_json = {
            "schema_version": 1,
            "status": "repair_ready",
            "candidate_id": "candidate-old",
            "execution": {"status": "failed", "error": "missing module"},
            "constraints": {"max_repair_attempts": 3},
        }
        metadata_json = {"stage": "candidate_verification_failed"}
        started_at = None
        completed_at = None
        expires_at = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "recipe_id": self.recipe_id,
                "created_by_user_id": self.created_by_user_id,
                "run_type": self.run_type,
                "status": self.status,
                "candidate_id": self.candidate_id,
                "repo_index_id": self.repo_index_id,
                "repo_url": self.repo_url,
                "sandbox_id": self.sandbox_id,
                "daytona_region": self.daytona_region,
                "preview_url": self.preview_url,
                "preview_urls": self.preview_urls_json,
                "launch_plan": self.launch_plan_json,
                "checks": self.checks_json,
                "failure_bundle": self.failure_bundle_json,
                "metadata": self.metadata_json,
                "started_at": None,
                "completed_at": None,
                "expires_at": None,
                "created_at": None,
                "updated_at": None,
            }

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return FakeSandboxRun()

    class FakeCodebaseAgentClient:
        async def repair_recipe_candidate(self, **kwargs):
            captured_agent_request.update(kwargs)
            return {
                "status": "repaired",
                "change_summary": "Use the package dev script instead of a missing file.",
                "commands_changed": ["frontend.command"],
                "confidence": 0.91,
                "blockers": [],
                "evidence": [{"path": "package.json", "reason": "dev script exists"}],
                "model": "test-agent",
                "usage": {"input_tokens": 10, "output_tokens": 20},
                "revised_candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "confidence": 0.0,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "npm run dev -- --host 0.0.0.0 --port 5173",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                    "evidence": [{"path": "package.json", "reason": "dev script exists"}],
                },
            }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRecipeRepo)
    monkeypatch.setattr(daytona_router, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)
    monkeypatch.setattr(daytona_router, "CodebaseAgentClient", FakeCodebaseAgentClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/repair",
        json={"organization_id": "org-123", "candidate_id": "candidate-old"},
    )

    assert response.status_code == 200
    payload = response.json()
    repaired_candidate = payload["recipe_candidate"]
    assert repaired_candidate["id"] != "candidate-old"
    assert repaired_candidate["source"] == "codebase_agent_repair"
    assert repaired_candidate["confidence"] == 0.0
    assert repaired_candidate["repair"]["previous_candidate_id"] == "candidate-old"
    assert repaired_candidate["repair"]["previous_candidate_snapshot"]["candidate_id"] == "candidate-old"
    assert repaired_candidate["repair"]["revised_candidate_snapshot"]["config"]["services"]["frontend"][
        "command"
    ].startswith("npm run dev")
    assert repaired_candidate["candidate"]["config"]["services"]["frontend"]["command"].startswith("npm run dev")
    assert payload["repair_attempt"]["status"] == "repaired"
    assert payload["repair_attempt"]["new_candidate_id"] == repaired_candidate["id"]
    assert payload["recipe"]["metadata"]["repair_attempts"][0]["id"] == payload["repair_attempt"]["id"]
    assert payload["recipe"]["metadata"]["recipe_candidate"]["id"] == repaired_candidate["id"]
    assert payload["recipe"]["metadata"]["sandbox_verification"]["status"] == "not_started"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == (
        "candidate_repaired_ready_for_verification"
    )
    assert payload["recipe"]["metadata"]["candidate_review"]["status"] == "pending"
    assert payload["recipe"]["metadata"]["workflow_state"]["next_action"] == "review_repaired_candidate"
    assert payload["recipe"]["metadata"]["workflow_state"]["requires_review"] is True
    assert payload["recipe"]["metadata"]["workflow_state"]["actions"]["can_verify_candidate"] is False
    assert captured_agent_request["repair_bundle"]["candidate_id"] == "candidate-old"
    assert captured_agent_request["metadata"]["source"] == "hobbes_backend_repo_demo_candidate_repair"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_candidate_repair_loop_queues_background_loop(monkeypatch) -> None:
    captured_schedule: dict = {}

    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

        async def flush(self):
            return None

        async def refresh(self, recipe):
            return None

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-old",
                "recipe_id": "recipe-123",
                "repo_index_id": "index-123",
                "repo_url": "https://github.com/acme/demo.git",
                "branch": "main",
                "candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "node /tmp/missing.js",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                },
            },
            "sandbox_verification": {
                "status": "failed",
                "sandbox_run_id": "run-failed",
                "candidate_id": "candidate-old",
                "error": "missing module",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": None,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            assert kwargs == {"recipe_id": "recipe-123", "organization_id": "org-123"}
            return recipe

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

    def fake_schedule(**kwargs):
        captured_schedule.update(kwargs)

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRecipeRepo)
    monkeypatch.setattr(daytona_router, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)
    monkeypatch.setattr(daytona_router, "_schedule_recipe_candidate_repair_loop", fake_schedule)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/repair-loop",
        json={
            "organization_id": "org-123",
            "candidate_id": "candidate-old",
            "max_attempts": 2,
            "preview_expires_in_seconds": 900,
            "metadata": {"source": "unit-test"},
        },
    )

    assert response.status_code == 202
    payload = response.json()
    repair_loop = payload["repair_loop"]
    assert repair_loop["status"] == "queued"
    assert repair_loop["current_candidate_id"] == "candidate-old"
    assert repair_loop["max_attempts"] == 2
    assert repair_loop["last_sandbox_run_id"] == "run-failed"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == "repair_loop_queued"
    assert payload["recipe"]["metadata"]["workflow_state"]["phase"] == "repair_loop_running"
    assert payload["recipe"]["metadata"]["workflow_state"]["next_action"] == "wait_for_repair_loop"
    assert captured_schedule["recipe_id"] == "recipe-123"
    assert captured_schedule["organization_id"] == "org-123"
    assert captured_schedule["repair_loop_id"] == repair_loop["id"]
    assert captured_schedule["max_attempts"] == 2
    assert captured_schedule["preview_expires_in_seconds"] == 900
    assert captured_schedule["metadata"] == {"source": "unit-test"}
    assert session.commits == 1


@pytest.mark.asyncio
async def test_repo_demo_recipe_candidate_repair_loop_repairs_and_reverifies(monkeypatch) -> None:
    launch_commands: list[str] = []
    repair_requests: list[dict] = []
    runs: list = []

    class FakeSession:
        def __init__(self):
            self.commits = 0
            self.rollbacks = 0
            self.closed = False

        async def commit(self):
            self.commits += 1

        async def rollback(self):
            self.rollbacks += 1

        async def close(self):
            self.closed = True

    session = FakeSession()

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-old",
                "recipe_id": "recipe-123",
                "repo_index_id": "index-123",
                "repo_url": "https://github.com/acme/demo.git",
                "branch": "main",
                "commit_sha": "abc123",
                "source": "openai_recipe_agent",
                "candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "confidence": 0.45,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "node /tmp/missing.js",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                    "evidence": [{"path": "package.json", "reason": "initial candidate"}],
                },
                "evidence_summary": {"file_count": 10},
            },
            "sandbox_verification": {"status": "not_started"},
            "repair_loop": {
                "id": "loop-123",
                "status": "queued",
                "current_candidate_id": "candidate-old",
                "max_attempts": 2,
            },
        }

    recipe = FakeRecipe()

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            assert kwargs == {"recipe_id": "recipe-123", "organization_id": "org-123"}
            return recipe

    class FakeSandboxRun:
        def __init__(self, *, run_id: str, **kwargs):
            self.id = run_id
            self.organization_id = kwargs["organization_id"]
            self.recipe_id = kwargs["recipe_id"]
            self.created_by_user_id = kwargs.get("created_by_user_id")
            self.run_type = kwargs["run_type"]
            self.status = kwargs["status"]
            self.candidate_id = kwargs.get("candidate_id")
            self.repo_index_id = kwargs.get("repo_index_id")
            self.repo_url = kwargs.get("repo_url")
            self.sandbox_id = None
            self.daytona_region = None
            self.preview_url = None
            self.preview_urls_json = []
            self.launch_plan_json = {}
            self.checks_json = []
            self.failure_bundle_json = None
            self.metadata_json = kwargs.get("metadata") or {}
            self.started_at = kwargs.get("started_at")
            self.completed_at = None
            self.expires_at = kwargs.get("expires_at")
            self.created_at = None
            self.updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "recipe_id": self.recipe_id,
                "created_by_user_id": self.created_by_user_id,
                "run_type": self.run_type,
                "status": self.status,
                "candidate_id": self.candidate_id,
                "repo_index_id": self.repo_index_id,
                "repo_url": self.repo_url,
                "sandbox_id": self.sandbox_id,
                "daytona_region": self.daytona_region,
                "preview_url": self.preview_url,
                "preview_urls": self.preview_urls_json,
                "launch_plan": self.launch_plan_json,
                "checks": self.checks_json,
                "failure_bundle": self.failure_bundle_json,
                "metadata": self.metadata_json,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
                "expires_at": self.expires_at.isoformat() if self.expires_at else None,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    class FakeSandboxRunRepo:
        def __init__(self, session):
            self.session = session

        async def create_run(self, **kwargs):
            run = FakeSandboxRun(run_id=f"run-{len(runs) + 1}", **kwargs)
            runs.append(run)
            return run

        async def mark_failed(self, run, **kwargs):
            run.status = "failed"
            run.completed_at = kwargs["completed_at"]
            run.sandbox_id = kwargs.get("sandbox_id")
            run.preview_url = kwargs.get("preview_url")
            run.preview_urls_json = kwargs.get("preview_urls") or []
            run.launch_plan_json = kwargs.get("launch_plan") or {}
            run.failure_bundle_json = kwargs["failure_bundle"]
            run.metadata_json = {**run.metadata_json, "error": kwargs["error"], **kwargs.get("metadata", {})}
            return run

        async def mark_passed(self, run, **kwargs):
            run.status = "passed"
            run.completed_at = kwargs["completed_at"]
            run.sandbox_id = kwargs["sandbox_id"]
            run.preview_url = kwargs["preview_url"]
            run.preview_urls_json = kwargs["preview_urls"]
            run.launch_plan_json = kwargs["launch_plan"]
            run.checks_json = kwargs["checks"]
            run.metadata_json = {**run.metadata_json, **kwargs.get("metadata", {})}
            return run

    async def fake_new_repo_demo_session():
        return session

    async def fake_launch_recipe_sandbox(**kwargs):
        command = kwargs["recipe"].config_json["services"]["frontend"]["command"]
        launch_commands.append(command)
        if len(launch_commands) == 1:
            raise repo_demo_repair_loop.DaytonaSandboxLaunchError(
                "Cannot find module /tmp/missing.js",
                sandbox=repo_demo_repair_loop.DaytonaSandboxSummary(
                    sandbox_id="sandbox-working",
                    name="failed-candidate",
                    state="started",
                    organization_id=kwargs["organization_id"],
                    labels={"hobbes_organization_id": kwargs["organization_id"]},
                    metadata={
                        "repositories": [{"name": "app", "path": "app"}],
                        "services": [{"name": "frontend", "cwd": "."}],
                    },
                ),
                previews=[],
            )
        sandbox = daytona_router.DaytonaSandboxResponse(
            sandbox_id="sandbox-repaired",
            name="candidate-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={"services": [{"name": "frontend"}]},
            preview=daytona_router.DaytonaSandboxPreviewResponse(
                url="https://candidate.example.com",
                expires_in_seconds=3600,
                service_name="frontend",
                port=5173,
            ),
        )
        return sandbox, {
            "repositories": [{"name": "app", "repo_url": kwargs["recipe"].repo_url}],
            "setup_steps": [{"name": "install dependencies"}],
            "services": [{"name": "frontend", "port": 5173}],
            "env_vars": {"NODE_ENV": "development"},
            "demo": {"loginUrl": "http://localhost:5173/login"},
        }

    class FakeCodebaseAgentClient:
        async def repair_recipe_candidate(self, **kwargs):
            repair_requests.append(kwargs)
            return {
                "status": "repaired",
                "change_summary": "Use the package dev script instead of a missing file.",
                "commands_changed": ["frontend.command"],
                "confidence": 0.91,
                "blockers": [],
                "evidence": [{"path": "package.json", "reason": "dev script exists"}],
                "model": "test-agent",
                "usage": {"input_tokens": 10, "output_tokens": 20},
                "revised_candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "confidence": 0.0,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "npm run dev -- --host 0.0.0.0 --port 5173",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                    "evidence": [{"path": "package.json", "reason": "dev script exists"}],
                },
            }

    monkeypatch.setattr(repo_demo_repair_loop, "new_repo_demo_session", fake_new_repo_demo_session)
    monkeypatch.setattr(repo_demo_repair_loop, "DaytonaDemoRecipeRepository", FakeRecipeRepo)
    monkeypatch.setattr(repo_demo_repair_loop, "DaytonaSandboxRunRepository", FakeSandboxRunRepo)

    await repo_demo_repair_loop.execute_recipe_candidate_repair_loop(
        recipe_id="recipe-123",
        organization_id="org-123",
        repair_loop_id="loop-123",
        max_attempts=2,
        preview_expires_in_seconds=3600,
        public=True,
        create_timeout_seconds=300,
        base_image="mcr.microsoft.com/playwright:v1.51.1-noble",
        metadata={"source": "unit-test"},
        requested_by_user_id="user-123",
        launch_recipe_sandbox=fake_launch_recipe_sandbox,
        codebase_agent_client_factory=FakeCodebaseAgentClient,
        logger=repo_demo_repair_loop.logging.getLogger("test-repair-loop"),
    )

    metadata = recipe.metadata_json
    assert session.rollbacks == 0
    assert session.closed is True
    assert launch_commands == [
        "node /tmp/missing.js",
        "npm run dev -- --host 0.0.0.0 --port 5173",
    ]
    assert [run.status for run in runs] == ["failed", "passed"]
    assert runs[0].sandbox_id == "sandbox-working"
    assert repair_requests[0]["repair_bundle"]["candidate_id"] == "candidate-old"
    assert repair_requests[0]["repair_bundle"]["constraints"]["attempt_count"] == 0
    assert repair_requests[0]["repair_bundle"]["repair_loop"]["id"] == "loop-123"
    assert repair_requests[0]["repair_bundle"]["repair_loop"]["working_sandbox"]["sandbox_id"] == (
        "sandbox-working"
    )
    assert repair_requests[0]["repair_bundle"]["execution"]["working_sandbox"]["sandbox_id"] == (
        "sandbox-working"
    )
    assert repair_requests[0]["repair_bundle"]["repair_environment"]["mode"] == (
        "reuse_existing_daytona_sandbox"
    )
    assert repair_requests[0]["metadata"]["source"] == "hobbes_backend_repo_demo_candidate_repair_loop"
    assert repair_requests[0]["metadata"]["repair_environment"]["sandbox_id"] == "sandbox-working"
    assert metadata["recipe_candidate"]["id"] != "candidate-old"
    assert metadata["recipe_candidate"]["source"] == "codebase_agent_repair"
    assert metadata["recipe_candidate"]["confidence"] == 0.0
    assert metadata["repair_attempts"][0]["status"] == "repaired"
    assert metadata["repair_attempts"][0]["repair_loop_id"] == "loop-123"
    assert metadata["sandbox_verification"]["status"] == "passed"
    assert metadata["sandbox_verification"]["sandbox_run_id"] == "run-2"
    assert metadata["repair_loop"]["status"] == "passed_pending_human_review"
    assert metadata["repair_loop"]["working_sandbox"]["sandbox_id"] == "sandbox-working"
    assert metadata["repair_loop"]["repair_attempt_count"] == 1
    assert metadata["repair_loop"]["verification_attempt_count"] == 2
    assert metadata["recipe_generation"]["status"] == "candidate_verified_pending_promotion"


@pytest.mark.unit
def test_repo_demo_recipe_candidate_review_records_audit_entry(monkeypatch) -> None:
    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-repaired",
                "recipe_id": "recipe-123",
                "repo_index_id": "index-123",
                "repo_url": "https://github.com/acme/demo.git",
                "branch": "main",
                "source": "codebase_agent_repair",
                "candidate": {
                    "status": "ok",
                    "package_manager": "npm",
                    "confidence": 0.91,
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "npm run dev -- --host 0.0.0.0 --port 5173",
                                "port": 5173,
                                "cwd": ".",
                            }
                        }
                    },
                    "env_template": {"VITE_API_URL": ""},
                    "demo": {},
                    "evidence": [{"path": "package.json", "reason": "dev script"}],
                },
                "repair": {
                    "attempt_id": "repair-123",
                    "previous_candidate_id": "candidate-old",
                    "change_summary": "Use the package dev script.",
                    "commands_changed": ["frontend.command"],
                    "previous_candidate_snapshot": {
                        "candidate_id": "candidate-old",
                        "config": {
                            "services": {
                                "frontend": {
                                    "command": "node /tmp/missing.js",
                                    "port": 5173,
                                    "cwd": ".",
                                }
                            },
                            "env_var_keys": [],
                        },
                        "env_template_keys": ["VITE_API_URL"],
                    },
                    "revised_candidate_snapshot": {
                        "candidate_id": "candidate-repaired",
                        "config": {
                            "services": {
                                "frontend": {
                                    "command": "npm run dev -- --host 0.0.0.0 --port 5173",
                                    "port": 5173,
                                    "cwd": ".",
                                }
                            },
                            "env_var_keys": [],
                        },
                        "env_template_keys": ["VITE_API_URL"],
                    },
                },
            },
            "sandbox_verification": {
                "status": "not_started",
                "candidate_id": "candidate-repaired",
                "sandbox_run_id": "run-failed",
            },
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "candidate_repaired_ready_for_verification",
                "stage": "candidate_repaired",
                "candidate_id": "candidate-repaired",
                "repair_attempt_id": "repair-123",
            },
            "repair_attempts": [{"id": "repair-123", "status": "repaired"}],
        }

        def to_dict(self):
            return _repo_demo_recipe_response_payload(
                metadata=self.metadata_json,
                status="draft",
            )

    recipe = FakeRecipe()

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            assert kwargs == {"recipe_id": "recipe-123", "organization_id": "org-123"}
            return recipe

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRecipeRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/review",
        json={
            "organization_id": "org-123",
            "candidate_id": "candidate-repaired",
            "decision": "approved",
            "notes": "Looks good after repair.",
            "metadata": {"source": "unit-test"},
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["review_entry"]["decision"] == "approved"
    assert payload["review_entry"]["candidate_id"] == "candidate-repaired"
    assert payload["review_entry"]["repair_attempt_id"] == "repair-123"
    assert payload["candidate_review"]["status"] == "approved"
    assert payload["candidate_review"]["required"] is False
    assert payload["candidate_review"]["candidate_diff"]["service_changes"][0]["changes"]["command"] == {
        "from": "node /tmp/missing.js",
        "to": "npm run dev -- --host 0.0.0.0 --port 5173",
    }
    assert payload["recipe"]["metadata"]["candidate_reviews"][0]["notes"] == "Looks good after repair."
    assert payload["recipe"]["metadata"]["workflow_state"]["next_action"] == "verify_repaired_candidate"
    assert payload["recipe"]["metadata"]["workflow_state"]["requires_review"] is False
    assert payload["recipe"]["metadata"]["workflow_state"]["actions"]["can_verify_candidate"] is True
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_candidate_promote_applies_verified_candidate(monkeypatch) -> None:
    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()

    async def fake_get_session():
        yield session

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "Acme App"
        repo_provider = "github"
        repo_url = "https://github.com/acme/demo.git"
        repo_full_name = "acme/demo"
        github_installation_id = "789"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {"services": {"frontend": {"command": "npm start", "port": 3000}}}
        env_template_json = {}
        demo_json = {}
        metadata_json = {
            "recipe_candidate": {
                "id": "candidate-123",
                "repo_index_id": "index-123",
                "commit_sha": "abc123",
                "branch": "main",
                "candidate": {
                    "status": "ok",
                    "package_manager": "pnpm",
                    "config": {
                        "services": {
                            "frontend": {
                                "command": "pnpm run dev -- --host 0.0.0.0 --port 5173 --strictPort",
                                "port": 5173,
                                "cwd": "apps/web",
                            }
                        },
                        "env": {"NODE_ENV": "development"},
                    },
                    "env_template": {"VITE_API_URL": "/api"},
                    "demo": {"loginUrl": "http://localhost:5173/login"},
                },
            },
            "sandbox_verification": {
                "status": "passed",
                "candidate_id": "candidate-123",
                "sandbox": {
                    "sandbox_id": "sandbox-candidate",
                    "preview": {"url": "https://candidate.example.com"},
                },
            },
            "recipe_generation": {
                "mode": "candidate_after_index",
                "status": "candidate_verified_pending_promotion",
                "candidate_id": "candidate-123",
            },
        }
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": (
                    self.last_verified_at.isoformat() if self.last_verified_at else None
                ),
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/recipe-candidate/promote",
        json={"organization_id": "org-123", "candidate_id": "candidate-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipe"]["status"] == "verified"
    assert payload["recipe"]["package_manager"] == "pnpm"
    assert payload["recipe"]["config"]["services"]["frontend"]["port"] == 5173
    assert payload["recipe"]["env_template"] == {"VITE_API_URL": "/api"}
    assert payload["recipe"]["demo"]["loginUrl"] == "http://localhost:5173/login"
    assert payload["recipe"]["last_sandbox_id"] == "sandbox-candidate"
    assert payload["recipe"]["last_preview_url"] == "https://candidate.example.com"
    assert payload["recipe"]["verified_commit_sha"] == "abc123"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == "verified"
    assert payload["recipe"]["metadata"]["recipe_generation"]["stage"] == "candidate_promoted"
    assert session.commits == 1


@pytest.mark.unit
def test_repo_demo_recipe_index_status_requires_submitted_job(monkeypatch) -> None:
    class FakeSession:
        async def commit(self):
            raise AssertionError("commit should not be called")

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        metadata_json = {}

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return FakeRecipe()

    class FakeCodeIndexingClient:
        def __init__(self):
            raise AssertionError("code indexing client should not be constructed")

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/index",
        params={"organization_id": "org-123"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "No code indexing job has been submitted for this recipe."


@pytest.mark.unit
def test_repo_demo_github_installation_upsert(monkeypatch) -> None:
    class FakeSession:
        async def commit(self):
            pass

    async def fake_get_session():
        yield FakeSession()

    class FakeInstallation:
        def to_dict(self):
            return {
                "id": "installation-row-1",
                "organization_id": "org-123",
                "created_by_user_id": None,
                "installation_id": "789",
                "account_login": "acme",
                "account_type": "Organization",
                "account_id": "42",
                "repository_selection": "selected",
                "permissions": {"contents": "read"},
                "metadata": {},
                "created_at": None,
                "updated_at": None,
            }

    class FakeInstallationRepo:
        def __init__(self, session):
            self.session = session

        async def create_or_update(self, **kwargs):
            return FakeInstallation()

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaGithubInstallationRepository", FakeInstallationRepo)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.put(
        "/api/daytona/sandboxes/repo-demo/github/installations",
        json={
            "organization_id": "org-123",
            "installation_id": "789",
            "account_login": "acme",
            "account_type": "Organization",
            "account_id": "42",
            "repository_selection": "selected",
            "permissions": {"contents": "read"},
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["installation_id"] == "789"
    assert payload["account_login"] == "acme"
    assert payload["permissions"]["contents"] == "read"


@pytest.mark.unit
def test_repo_demo_github_install_url(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router.github_app_service, "app_slug", "hobbes-demo")
    monkeypatch.setattr(daytona_router.github_app_service, "install_url", "")
    monkeypatch.setattr(daytona_router.github_app_service, "state_secret", "state-secret")

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/repo-demo/github/install-url",
        params={
            "organization_id": "org-123",
            "redirect_path": "/settings/repo-demos/github/callback",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["url"].startswith("https://github.com/apps/hobbes-demo/installations/new?state=")
    state_payload = daytona_router.github_app_service.verify_install_state(payload["state"])
    assert state_payload["organization_id"] == "org-123"
    assert state_payload["redirect_path"] == "/settings/repo-demos/github/callback"


@pytest.mark.unit
def test_repo_demo_github_installation_sync_fetches_metadata(monkeypatch) -> None:
    captured: dict = {}

    class FakeSession:
        async def commit(self):
            pass

    async def fake_get_session():
        yield FakeSession()

    class FakeInstallation:
        def to_dict(self):
            return {
                "id": "installation-row-1",
                "organization_id": "org-123",
                "created_by_user_id": None,
                "installation_id": "789",
                "account_login": "acme",
                "account_type": "Organization",
                "account_id": "42",
                "repository_selection": "selected",
                "permissions": {"contents": "read"},
                "metadata": {"setup_action": "install", "state_verified": True},
                "created_at": None,
                "updated_at": None,
            }

    class FakeInstallationRepo:
        def __init__(self, session):
            self.session = session

        async def create_or_update(self, **kwargs):
            captured.update(kwargs)
            return FakeInstallation()

    async def fake_get_installation(installation_id):
        return {
            "installation_id": str(installation_id),
            "account_login": "acme",
            "account_type": "Organization",
            "account_id": "42",
            "repository_selection": "selected",
            "permissions": {"contents": "read"},
            "metadata": {"html_url": "https://github.com/organizations/acme/settings/installations/789"},
        }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router.github_app_service, "state_secret", "state-secret")
    monkeypatch.setattr(daytona_router.github_app_service, "get_installation", fake_get_installation)
    monkeypatch.setattr(daytona_router, "DaytonaGithubInstallationRepository", FakeInstallationRepo)

    state = daytona_router.github_app_service.sign_install_state(organization_id="org-123")
    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/github/installations/sync",
        json={
            "organization_id": "org-123",
            "installation_id": "789",
            "setup_action": "install",
            "state": state,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["installation_id"] == "789"
    assert payload["account_login"] == "acme"
    assert captured["account_id"] == "42"
    assert captured["metadata"]["setup_action"] == "install"
    assert captured["metadata"]["state_verified"] is True


@pytest.mark.unit
def test_repo_demo_github_draft_recipe_fetches_files_and_creates_recipe(monkeypatch) -> None:
    captured_recipe: dict = {}

    class FakeSession:
        async def commit(self):
            pass

    async def fake_get_session():
        yield FakeSession()

    class FakeInstallationRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return SimpleNamespace(installation_id=kwargs["installation_id"])

    class FakeRecipe:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.id = "recipe-123"
            self.repo_url = kwargs["repo_url"]
            self.repo_provider = kwargs["repo_provider"]
            self.repo_full_name = kwargs["repo_full_name"]
            self.github_installation_id = str(kwargs["github_installation_id"])
            self.github_repository_id = str(kwargs["github_repository_id"])
            self.branch = kwargs["branch"]
            self.root_dir = kwargs["root_dir"]
            self.metadata_json = kwargs["metadata"]

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.kwargs["organization_id"],
                "created_by_user_id": None,
                "name": self.kwargs["name"],
                "repo_provider": self.kwargs["repo_provider"],
                "repo_url": self.kwargs["repo_url"],
                "repo_full_name": self.kwargs["repo_full_name"],
                "github_installation_id": str(self.kwargs["github_installation_id"]),
                "github_repository_id": str(self.kwargs["github_repository_id"]),
                "branch": self.kwargs["branch"],
                "root_dir": self.kwargs["root_dir"],
                "package_manager": self.kwargs["package_manager"],
                "config": self.kwargs["config"],
                "env_template": self.kwargs["env_template"],
                "demo": self.kwargs["demo"],
                "metadata": self.metadata_json,
                "status": "draft",
                "last_verified_at": None,
                "verified_commit_sha": None,
                "verified_branch": None,
                "last_sandbox_id": None,
                "last_preview_url": None,
                "last_launch_metadata": None,
                "last_error": None,
                "created_at": None,
                "updated_at": None,
            }

    class FakeRecipeRepo:
        def __init__(self, session):
            self.session = session

        async def create_recipe(self, **kwargs):
            captured_recipe.update(kwargs)
            return FakeRecipe(**kwargs)

    class FakeCodeIndexingClient:
        async def create_repo_index_job(self, **kwargs):
            captured_recipe["index_job"] = kwargs
            return {
                "id": "job-123",
                "status": "queued",
                "repo_index_id": None,
                "repo_url": kwargs["repo_url"],
            }

    async def fake_fetch_repository_setup_files(**kwargs):
        return {
            "package-lock.json": "{}",
            "client/package.json": json.dumps(
                {
                    "scripts": {"start": "vite"},
                    "dependencies": {"react": "18.2.0"},
                }
            ),
            "server/package.json": json.dumps(
                {
                    "scripts": {"dev": "nodemon"},
                    "dependencies": {"express": "4.18.0"},
                }
            ),
        }

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaGithubInstallationRepository", FakeInstallationRepo)
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRecipeRepo)
    monkeypatch.setattr(daytona_router, "CodeIndexingClient", FakeCodeIndexingClient)
    monkeypatch.setattr(
        daytona_router.github_app_service,
        "fetch_repository_setup_files",
        fake_fetch_repository_setup_files,
    )

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/github/recipes/draft",
        json={
            "organization_id": "org-123",
            "installation_id": "789",
            "repo_full_name": "acme/demo",
            "github_repository_id": "456",
            "default_branch": "main",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["recipe"]["repo_full_name"] == "acme/demo"
    assert payload["recipe"]["github_installation_id"] == "789"
    assert payload["analysis"]["config"]["services"]["frontend"]["cwd"] == "client"
    assert payload["indexing_job"]["id"] == "job-123"
    assert payload["recipe"]["metadata"]["code_indexing"]["job_id"] == "job-123"
    assert payload["recipe"]["metadata"]["recipe_generation"]["mode"] == "candidate_after_index"
    assert payload["recipe"]["metadata"]["recipe_generation"]["status"] == "indexing"
    assert payload["recipe"]["metadata"]["recipe_generation"]["provisional_config_kind"] == "package_metadata_heuristic"
    assert captured_recipe["metadata"]["analysis_source"] == "inferred"
    assert captured_recipe["index_job"]["trigger"] == "repo_demo_recipe_draft"
    assert captured_recipe["index_job"]["target_ref"] == "main"
    assert captured_recipe["index_job"]["metadata"]["candidate_mode"] == "candidate_after_index"


@pytest.mark.unit
def test_repo_demo_recipe_verify_launches_and_marks_verified(monkeypatch) -> None:
    captured_launch: dict = {}
    recipe_state: dict = {}

    class FakeSession:
        async def commit(self):
            recipe_state["commits"] = recipe_state.get("commits", 0) + 1

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "PERN Store"
        repo_provider = "github"
        repo_url = "https://github.com/dhatGuy/PERN-Store.git"
        repo_full_name = "dhatGuy/PERN-Store"
        github_installation_id = "123"
        github_repository_id = "456"
        branch = "main"
        root_dir = None
        package_manager = "npm"
        config_json = {
            "services": {
                "frontend": {"command": "npm start", "port": 3000, "cwd": "client"}
            },
            "env": {"NODE_ENV": "development"},
        }
        env_template_json = {"HOBBES_SANDBOX": "true"}
        demo_json = {"loginUrl": "http://localhost:3000/login"}
        metadata_json = {}
        status = "draft"
        last_verified_at = None
        verified_commit_sha = None
        verified_branch = None
        last_sandbox_id = None
        last_preview_url = None
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": self.last_verified_at,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

        async def mark_verifying(self, recipe):
            recipe.status = "verifying"
            return recipe

        async def mark_verified(self, recipe, **kwargs):
            recipe.status = "verified"
            recipe.last_sandbox_id = kwargs["sandbox_id"]
            recipe.last_preview_url = kwargs["preview_url"]
            recipe.last_launch_metadata_json = kwargs["launch_metadata"]
            return recipe

        async def mark_failed(self, recipe, *, error):
            recipe.status = "failed"
            recipe.last_error = error
            return recipe

    async def fake_launch_from_config(**kwargs):
        captured_launch.update(kwargs)
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-verified",
            name="hobbes-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={"services": [{"name": "frontend"}]},
        )
        preview = SimpleNamespace(
            url="https://verified.example.com",
            expires_in_seconds=3600,
            service_name="frontend",
            port=3000,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    async def fake_clone_auth_for_repository(**kwargs):
        captured_launch["clone_auth_request"] = kwargs
        return {"type": "github_token", "token": "github-token", "username": "x-access-token"}

    monkeypatch.setattr(
        daytona_router.github_app_service,
        "clone_auth_for_repository",
        fake_clone_auth_for_repository,
    )

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/verify",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipe"]["status"] == "verified"
    assert payload["recipe"]["last_preview_url"] == "https://verified.example.com"
    assert payload["sandbox"]["sandbox_id"] == "sandbox-verified"
    assert captured_launch["env_vars"]["NODE_ENV"] == "development"
    assert captured_launch["env_vars"]["HOBBES_SANDBOX"] == "true"
    assert captured_launch["repositories"][0]["auth"]["type"] == "github_token"
    assert captured_launch["clone_auth_request"]["repository_id"] == "456"
    assert recipe_state["commits"] >= 2


@pytest.mark.unit
def test_repo_demo_recipe_launch_requires_verified_recipe(monkeypatch) -> None:
    captured_launch: dict = {}

    class FakeSession:
        pass

    async def fake_get_session():
        yield FakeSession()

    class FakeRecipe:
        id = "recipe-123"
        organization_id = "org-123"
        created_by_user_id = None
        name = "PERN Store"
        repo_provider = "github"
        repo_url = "https://github.com/dhatGuy/PERN-Store.git"
        repo_full_name = "dhatGuy/PERN-Store"
        github_installation_id = "123"
        github_repository_id = "456"
        branch = None
        root_dir = None
        package_manager = "npm"
        config_json = {
            "services": {
                "frontend": {"command": "npm start", "port": 3000, "cwd": "client"}
            }
        }
        env_template_json = {"HOBBES_SANDBOX": "true"}
        demo_json = {}
        metadata_json = {}
        status = "verified"
        last_verified_at = None
        verified_commit_sha = "abc123"
        verified_branch = "main"
        last_sandbox_id = "sandbox-last"
        last_preview_url = "https://last.example.com"
        last_launch_metadata_json = None
        last_error = None
        created_at = None
        updated_at = None

        def to_dict(self):
            return {
                "id": self.id,
                "organization_id": self.organization_id,
                "created_by_user_id": self.created_by_user_id,
                "name": self.name,
                "repo_provider": self.repo_provider,
                "repo_url": self.repo_url,
                "repo_full_name": self.repo_full_name,
                "github_installation_id": self.github_installation_id,
                "github_repository_id": self.github_repository_id,
                "branch": self.branch,
                "root_dir": self.root_dir,
                "package_manager": self.package_manager,
                "config": self.config_json,
                "env_template": self.env_template_json,
                "demo": self.demo_json,
                "metadata": self.metadata_json,
                "status": self.status,
                "last_verified_at": self.last_verified_at,
                "verified_commit_sha": self.verified_commit_sha,
                "verified_branch": self.verified_branch,
                "last_sandbox_id": self.last_sandbox_id,
                "last_preview_url": self.last_preview_url,
                "last_launch_metadata": self.last_launch_metadata_json,
                "last_error": self.last_error,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }

    recipe = FakeRecipe()

    class FakeRepo:
        def __init__(self, session):
            self.session = session

        async def get_for_org(self, **kwargs):
            return recipe

    async def fake_launch_from_config(**kwargs):
        captured_launch.update(kwargs)
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-prospect",
            name="hobbes-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={"timing": {"total_seconds": 12.3}},
        )
        preview = SimpleNamespace(
            url="https://prospect.example.com",
            expires_in_seconds=3600,
            service_name="frontend",
            port=3000,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "DaytonaDemoRecipeRepository", FakeRepo)
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    async def fake_clone_auth_for_repository(**kwargs):
        captured_launch["clone_auth_request"] = kwargs
        return {"type": "github_token", "token": "github-token", "username": "x-access-token"}

    monkeypatch.setattr(
        daytona_router.github_app_service,
        "clone_auth_for_repository",
        fake_clone_auth_for_repository,
    )

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/launch",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["recipe"]["status"] == "verified"
    assert payload["sandbox"]["sandbox_id"] == "sandbox-prospect"
    assert payload["sandbox"]["preview"]["url"] == "https://prospect.example.com"
    assert captured_launch["env_vars"]["HOBBES_SANDBOX"] == "true"
    assert captured_launch["repositories"][0]["auth"]["type"] == "github_token"
    assert captured_launch["clone_auth_request"]["installation_id"] == "123"

    recipe.status = "draft"
    blocked = client.post(
        "/api/daytona/sandboxes/repo-demo/recipes/recipe-123/launch",
        json={"organization_id": "org-123"},
    )
    assert blocked.status_code == 409
