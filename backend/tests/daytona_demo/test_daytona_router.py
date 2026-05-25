from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from daytona_demo.agent import AgentDecision
from daytona_demo.agent import _safety_for_element
from daytona_demo import remote_browser_agent
from daytona_demo import router as daytona_router


@pytest.mark.unit
def test_remote_fast_action_command_recognizes_direct_scroll() -> None:
    parsed = remote_browser_agent._remote_fast_action_command("scroll down", width=1600, height=900)

    assert parsed is not None
    command, rationale = parsed
    assert command == {
        "type": "scroll",
        "direction": "down",
        "amount": 600,
        "x": 800,
        "y": 450,
    }
    assert "direct control" in rationale.lower()


@pytest.mark.unit
def test_remote_fast_action_command_recognizes_key_press() -> None:
    parsed = remote_browser_agent._remote_fast_action_command("press enter", width=1600, height=900)

    assert parsed is not None
    command, _ = parsed
    assert command == {"type": "key", "key": "Enter"}


@pytest.mark.unit
def test_remote_fast_action_command_leaves_demo_requests_for_visual_planner() -> None:
    parsed = remote_browser_agent._remote_fast_action_command(
        "show me how knowledge gaps works",
        width=1600,
        height=900,
    )

    assert parsed is None


@pytest.mark.unit
def test_remote_agent_step_budget_infers_demo_budget() -> None:
    assert remote_browser_agent._remote_agent_step_budget_for(
        "show me how knowledge gaps works",
        requested_max_steps=1,
    ) == 4


@pytest.mark.unit
def test_remote_agent_step_budget_keeps_direct_commands_single_step() -> None:
    assert remote_browser_agent._remote_agent_step_budget_for(
        "click the first person",
        requested_max_steps=1,
    ) == 1


@pytest.mark.unit
def test_remote_agent_step_budget_respects_explicit_budget() -> None:
    assert remote_browser_agent._remote_agent_step_budget_for(
        "show me analytics",
        requested_max_steps=3,
    ) == 3


@pytest.mark.unit
def test_remote_agent_sse_formats_named_json_event() -> None:
    event = remote_browser_agent._remote_agent_sse("action_started", {"step_index": 2, "message": "Opening People"})

    assert event.startswith("event: action_started\n")
    assert 'data: {"step_index": 2, "message": "Opening People"}' in event
    assert event.endswith("\n\n")


@pytest.mark.unit
def test_remote_page_settle_signature_tracks_loading_state() -> None:
    signature = remote_browser_agent._remote_page_settle_signature(
        {
            "url": "https://example.com",
            "title": "Demo",
            "readyState": "complete",
            "scrollX": 0,
            "scrollY": 100,
            "bodyTextLength": 42,
            "interactiveCount": 7,
            "loadingCount": 1,
        }
    )

    assert signature == ("https://example.com", "Demo", "complete", 0, 100, 42, 7, 1)


@pytest.mark.unit
def test_remote_image_fingerprint_is_stable_for_same_visual_content() -> None:
    def image_bytes(color: str, *, split: bool = False) -> bytes:
        output = BytesIO()
        image = Image.new("RGB", (64, 64), color=color)
        if split:
            for x in range(32, 64):
                for y in range(64):
                    image.putpixel((x, y), (0, 0, 0))
        image.save(output, format="JPEG", quality=90)
        return output.getvalue()

    first = remote_browser_agent._remote_image_fingerprint(image_bytes("white"))
    second = remote_browser_agent._remote_image_fingerprint(image_bytes("white"))
    different = remote_browser_agent._remote_image_fingerprint(image_bytes("white", split=True))

    assert remote_browser_agent._remote_fingerprint_distance(first, second) == 0
    assert (remote_browser_agent._remote_fingerprint_distance(first, different) or 0) > 0


@pytest.mark.unit
def test_remote_ready_completion_decision_converts_visual_format_failure_to_completed() -> None:
    blocked_decision = AgentDecision(
        observation="The visual agent could not produce a live screen action.",
        rationale="Reason: visual_decision_unavailable.",
        narration="I need a fresh visual read of the page before taking another action.",
        candidates=[],
        selected_command=None,
        safety={"blocked": True, "reason": "visual_decision_unavailable"},
        target_resolution={"planner": "visual"},
    )
    previous_steps = [
        {
            "post_action_observation": {
                "screen_state_assessment": {
                    "status": "ready",
                    "summary": "The person profile is visible with sessions and details.",
                    "confidence": 0.9,
                }
            }
        }
    ]

    decision = remote_browser_agent._remote_ready_completion_decision(
        blocked_decision=blocked_decision,
        previous_steps=previous_steps,
    )

    assert decision is not None
    assert decision.selected_command is None
    assert decision.safety["blocked"] is False
    assert decision.safety["reason"] == "ready_after_previous_action"


@pytest.mark.unit
def test_safety_ignores_ambient_nearby_blocked_text_for_safe_navigation_target() -> None:
    safety = _safety_for_element(
        {
            "role": "button",
            "text": "All Slides",
            "nearby_text": "Delete Billing Sign out",
        },
        allow_submit=False,
        allow_sensitive=False,
        policy={"blocked_text": ["Delete", "Billing", "Sign out"]},
    )

    assert safety["safe_for_click"] is True
    assert safety["reasons"] == []


@pytest.mark.unit
def test_launch_allows_auth_bypass_in_non_prod(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-123",
            name="hobbes-test",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={},
        )
        preview = SimpleNamespace(
            url="https://preview.example.com",
            expires_in_seconds=3600,
            service_name="platform",
            port=3000,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", raising=False)
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch",
        json={
            "organization_id": "org-123",
            "repositories": [
                {
                    "name": "platform",
                    "repo_url": "git@github.com:HiHobbes/hobbesPlatform.git",
                }
            ],
            "services": [
                {
                    "name": "platform",
                    "command": "npm run dev -- --host 0.0.0.0",
                    "port": 3000,
                    "primary": True,
                }
            ],
        },
    )

    assert response.status_code == 201
    assert response.json()["sandbox_id"] == "sandbox-123"
    assert response.json()["preview"]["url"] == "https://preview.example.com"


@pytest.mark.unit
def test_auth_bypass_is_disabled_in_prod(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch",
        json={
            "organization_id": "org-123",
            "repositories": [
                {
                    "name": "platform",
                    "repo_url": "git@github.com:HiHobbes/hobbesPlatform.git",
                }
            ],
            "services": [
                {
                    "name": "platform",
                    "command": "npm run dev -- --host 0.0.0.0",
                    "port": 3000,
                    "primary": True,
                }
            ],
        },
    )

    assert response.status_code in {401, 403}








@pytest.mark.unit
def test_launch_from_recipe_returns_handoff_contract(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        assert kwargs["repositories"][0]["name"] == "backend"
        assert kwargs["repositories"][1]["name"] == "frontend"
        assert kwargs["env_vars"]["SUPABASE_DB_HOST"] == "127.0.0.1"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-hobbes",
            name="hobbes-recipe-demo",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={
                "services": [
                    {"name": "backend", "log_path": "/tmp/hobbes-daytona/backend.log"},
                    {"name": "frontend", "log_path": "/tmp/hobbes-daytona/frontend.log"},
                ],
                "timing": {
                    "clone_seconds": 1.25,
                    "setup_steps": [
                        {"name": "provision postgres", "seconds": 2.0},
                        {"name": "migrate database", "seconds": 0.5},
                        {"name": "seed demo data", "seconds": 1.0},
                    ],
                    "service_readiness": [
                        {"name": "backend", "seconds": 3.0},
                        {"name": "frontend", "seconds": 4.0},
                    ],
                    "total_seconds": 12.5,
                },
            },
        )
        preview = SimpleNamespace(
            url="https://5173-preview.daytona.test",
            expires_in_seconds=3600,
            service_name="frontend",
            port=5173,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", raising=False)
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch-from-recipe",
        json={"organization_id": "org-123", "recipe": "hobbes"},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["sandbox_id"] == "sandbox-hobbes"
    assert payload["preview_url"] == "https://5173-preview.daytona.test"
    assert payload["demo_credentials"] == {
        "email": "demo@hihobbes.com",
        "password": "demo",
    }
    assert payload["demo_context"]["demo_surfaces"] == ["Accounts", "People", "Sessions", "Knowledge Gaps"]
    assert [phase["name"] for phase in payload["phase_statuses"]] == [
        "clone",
        "postgres",
        "migrate",
        "seed",
        "backend",
        "frontend",
    ]
    assert payload["phase_statuses"][1]["status"] == "ready"
    assert payload["diagnostics"]["launch_mode"] == "cold"
    assert payload["diagnostics"]["cold_start_seconds"] == 12.5


@pytest.mark.unit
def test_generic_recipe_launch_route_uses_path_recipe_id(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        assert kwargs["repositories"][0]["name"] == "backend"
        assert kwargs["repositories"][1]["name"] == "frontend"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-generic-hobbes",
            name="hobbes-recipe-demo",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={"timing": {"total_seconds": 4.5}},
        )
        preview = SimpleNamespace(
            url="https://5173-generic-preview.daytona.test",
            expires_in_seconds=3600,
            service_name="frontend",
            port=5173,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", raising=False)
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/recipes/hobbes/launch",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["sandbox_id"] == "sandbox-generic-hobbes"
    assert payload["preview_url"] == "https://5173-generic-preview.daytona.test"
    assert payload["diagnostics"]["sandbox_metadata"]["recipe"]["name"] == "hobbes"


@pytest.mark.unit
def test_generic_recipe_launch_route_rejects_unknown_recipe(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/recipes/acme/launch",
        json={"organization_id": "org-123"},
    )

    assert response.status_code == 404
    assert "Unknown customer demo recipe 'acme'" in response.json()["detail"]


@pytest.mark.unit
def test_recipe_preflight_reports_missing_github_auth(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/recipe/preflight",
        params={"organization_id": "org-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["daytona_auth_configured"] is True
    assert payload["github_auth_configured"] is False
    assert payload["github_auth_source"] == "missing"
    assert payload["ready_for_prepare"] is False
    assert payload["ready_for_cold_launch"] is False
    assert payload["ready_for_snapshot_launch"] is False
    assert payload["checks"][2]["name"] == "github_auth"
    assert payload["checks"][2]["status"] == "missing"


@pytest.mark.unit
def test_recipe_preflight_validates_github_app_installation(monkeypatch) -> None:
    async def fake_create_installation_clone_token(installation_id, **kwargs):
        captured_token_request["installation_id"] = installation_id
        captured_token_request.update(kwargs)
        return SimpleNamespace(token="installation-token")

    captured_token_request: dict = {}
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID", "127956452")
    monkeypatch.setenv("DAYTONA_HOBBES_SNAPSHOT_ID", "hobbes-snapshot")
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(
        daytona_router.github_app_service,
        "create_installation_clone_token",
        fake_create_installation_clone_token,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.get(
        "/api/daytona/sandboxes/recipe/preflight",
        params={"organization_id": "org-123"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["github_auth_configured"] is True
    assert payload["github_auth_source"] == "github_app"
    assert payload["ready_for_prepare"] is True
    assert payload["ready_for_snapshot_launch"] is True
    assert captured_token_request["installation_id"] == "127956452"
    assert captured_token_request["required_repositories"] == [
        "HiHobbes/hobbesBackend",
        "HiHobbes/hobbesPlatform",
    ]


@pytest.mark.unit
def test_prepare_recipe_returns_snapshot_contract(monkeypatch) -> None:
    async def fake_prepare_snapshot_from_config(**kwargs):
        assert kwargs["repositories"][0]["name"] == "backend"
        assert kwargs["repositories"][1]["name"] == "frontend"
        assert kwargs["snapshot_name"] == "hobbes-test-snapshot"
        assert kwargs["base_snapshot_id"] == "hobbes-runtime-playwright"
        assert kwargs["setup_steps"][0]["name"] == "install backend"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-prepare",
            name="hobbes-test-snapshot-prepare",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={
                "launch_mode": "prepare",
                "snapshot_name": kwargs["snapshot_name"],
                "timing": {
                    "clone_seconds": 1.0,
                    "setup_steps": [
                        {"name": "provision postgres", "seconds": 2.0},
                        {"name": "migrate database", "seconds": 3.0},
                        {"name": "seed demo data", "seconds": 4.0},
                    ],
                    "snapshot_create_seconds": 5.0,
                    "total_prepare_seconds": 20.0,
                },
            },
        )
        return SimpleNamespace(
            snapshot_name=kwargs["snapshot_name"],
            sandbox=sandbox,
            metadata=sandbox.metadata,
        )

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.setenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", "hobbes-runtime-playwright")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "prepare_snapshot_from_config",
        fake_prepare_snapshot_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/prepare-recipe",
        json={
            "organization_id": "org-123",
            "recipe": "hobbes",
            "snapshot_name": "hobbes-test-snapshot",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["snapshot_name"] == "hobbes-test-snapshot"
    assert payload["sandbox_id"] == "sandbox-prepare"
    assert payload["diagnostics"]["sandbox_metadata"]["recipe"]["base_snapshot_id"] == "hobbes-runtime-playwright"
    assert [phase["name"] for phase in payload["phase_statuses"]] == [
        "clone",
        "postgres",
        "migrate",
        "seed",
        "snapshot",
    ]
    assert payload["phase_statuses"][-1]["seconds"] == 5.0
    assert payload["diagnostics"]["launch_mode"] == "prepare"
    assert payload["diagnostics"]["cold_start_seconds"] == 20.0
    assert payload["demo_context"]["routes"] == ["/accounts", "/people", "/analytics/sessions", "/knowledge-gaps"]


@pytest.mark.unit
def test_generic_recipe_prepare_route_uses_path_recipe_id(monkeypatch) -> None:
    async def fake_prepare_snapshot_from_config(**kwargs):
        assert kwargs["repositories"][0]["name"] == "backend"
        assert kwargs["repositories"][1]["name"] == "frontend"
        assert kwargs["snapshot_name"] == "hobbes-generic-snapshot"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-generic-prepare",
            name="hobbes-generic-snapshot-prepare",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={
                "launch_mode": "prepare",
                "snapshot_name": kwargs["snapshot_name"],
                "timing": {"snapshot_create_seconds": 1.0, "total_prepare_seconds": 2.0},
            },
        )
        return SimpleNamespace(
            snapshot_name=kwargs["snapshot_name"],
            sandbox=sandbox,
            metadata=sandbox.metadata,
        )

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "prepare_snapshot_from_config",
        fake_prepare_snapshot_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/recipes/hobbes/prepare",
        json={
            "organization_id": "org-123",
            "snapshot_name": "hobbes-generic-snapshot",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["snapshot_name"] == "hobbes-generic-snapshot"
    assert payload["sandbox_id"] == "sandbox-generic-prepare"
    assert payload["diagnostics"]["sandbox_metadata"]["recipe"]["name"] == "hobbes"


@pytest.mark.unit
def test_prepare_recipe_can_use_github_app_installation_token(monkeypatch) -> None:
    async def fake_create_installation_clone_token(installation_id, **kwargs):
        kwargs["installation_id"] = installation_id
        captured_token_request.update(kwargs)
        return SimpleNamespace(token="installation-token")

    async def fake_prepare_snapshot_from_config(**kwargs):
        captured_prepare.update(kwargs)
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-prepare",
            name="hobbes-test-snapshot-prepare",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={
                "launch_mode": "prepare",
                "snapshot_name": kwargs["snapshot_name"],
                "timing": {
                    "clone_seconds": 1.0,
                    "setup_steps": [],
                    "snapshot_create_seconds": 1.0,
                    "total_prepare_seconds": 2.0,
                },
            },
        )
        return SimpleNamespace(
            snapshot_name=kwargs["snapshot_name"],
            sandbox=sandbox,
            metadata=sandbox.metadata,
        )

    captured_token_request: dict = {}
    captured_prepare: dict = {}
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID", "127956452")
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(
        daytona_router.github_app_service,
        "create_installation_clone_token",
        fake_create_installation_clone_token,
    )
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "prepare_snapshot_from_config",
        fake_prepare_snapshot_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/prepare-recipe",
        json={
            "organization_id": "org-123",
            "recipe": "hobbes",
            "snapshot_name": "hobbes-test-snapshot",
        },
    )

    assert response.status_code == 201
    assert captured_token_request["installation_id"] == "127956452"
    assert captured_token_request["required_repositories"] == [
        "HiHobbes/hobbesBackend",
        "HiHobbes/hobbesPlatform",
    ]
    assert captured_prepare["repositories"][0]["auth"]["token"] == "installation-token"
    assert captured_prepare["repositories"][1]["auth"]["token"] == "installation-token"


@pytest.mark.unit
def test_prepare_recipe_requires_github_token(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID", raising=False)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/prepare-recipe",
        json={"organization_id": "org-123", "recipe": "hobbes"},
    )

    assert response.status_code == 422
    assert "required to prepare" in response.json()["detail"]


@pytest.mark.unit
def test_prepare_recipe_requires_daytona_auth(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.delenv("DAYTONA_API_KEY", raising=False)
    monkeypatch.delenv("DAYTONA_JWT_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_ORGANIZATION_ID", raising=False)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/prepare-recipe",
        json={"organization_id": "org-123", "recipe": "hobbes"},
    )

    assert response.status_code == 422
    assert "DAYTONA_API_KEY is required" in response.json()["detail"]


@pytest.mark.unit
def test_launch_from_recipe_requires_github_token_for_cold_launch(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_GITHUB_INSTALLATION_ID", raising=False)
    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch-from-recipe",
        json={"organization_id": "org-123", "recipe": "hobbes"},
    )

    assert response.status_code == 422
    assert "github_token is required" in response.json()["detail"]


@pytest.mark.unit
def test_launch_from_recipe_requires_daytona_auth_for_snapshot(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.delenv("DAYTONA_API_KEY", raising=False)
    monkeypatch.delenv("DAYTONA_JWT_TOKEN", raising=False)
    monkeypatch.delenv("DAYTONA_ORGANIZATION_ID", raising=False)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch-from-recipe",
        json={
            "organization_id": "org-123",
            "recipe": "hobbes",
            "snapshot_id": "hobbes-snapshot-123",
        },
    )

    assert response.status_code == 422
    assert "DAYTONA_API_KEY is required" in response.json()["detail"]


@pytest.mark.unit
def test_launch_from_recipe_uses_snapshot_when_provided(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        assert kwargs["snapshot_id"] == "hobbes-snapshot-123"
        assert kwargs["skip_setup_when_snapshot"] is True
        assert kwargs["snapshot_setup_steps"][0]["name"] == "start postgres"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-hobbes-snapshot",
            name="hobbes-recipe-demo",
            state="started",
            organization_id=kwargs["organization_id"],
            labels={"hobbes_organization_id": kwargs["organization_id"]},
            metadata={
                "launch_mode": "snapshot",
                "setup_skipped": True,
                "services": [
                    {"name": "backend", "log_path": "/tmp/hobbes-daytona/backend.log"},
                    {"name": "frontend", "log_path": "/tmp/hobbes-daytona/frontend.log"},
                ],
                "timing": {
                    "launch_mode": "snapshot",
                    "clone_seconds": 0,
                    "setup_steps": [
                        {"name": "provision postgres", "seconds": 0, "status": "skipped"},
                        {"name": "migrate database", "seconds": 0, "status": "skipped"},
                        {"name": "seed demo data", "seconds": 0, "status": "skipped"},
                    ],
                    "snapshot_setup_steps": [
                        {"name": "start postgres", "seconds": 0.75, "status": "completed"},
                    ],
                    "service_readiness": [
                        {"name": "backend", "seconds": 1.5},
                        {"name": "frontend", "seconds": 2.5},
                    ],
                    "total_seconds": 4.0,
                },
            },
        )
        preview = SimpleNamespace(
            url="https://5173-snapshot.daytona.test",
            expires_in_seconds=3600,
            service_name="frontend",
            port=5173,
        )
        return sandbox, [preview]

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_API_KEY", "daytona-key")
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/launch-from-recipe",
        json={
            "organization_id": "org-123",
            "recipe": "hobbes",
            "snapshot_id": "hobbes-snapshot-123",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["diagnostics"]["launch_mode"] == "snapshot"
    assert payload["diagnostics"]["cold_start_seconds"] == 0
    assert payload["diagnostics"]["snapshot_start_seconds"] == 4.0
    assert payload["phase_statuses"][0]["status"] == "skipped"
    assert payload["phase_statuses"][2]["status"] == "skipped"
    assert payload["phase_statuses"][3]["status"] == "skipped"
    assert payload["diagnostics"]["sandbox_metadata"]["recipe"]["snapshot_id"] == "hobbes-snapshot-123"


@pytest.mark.unit
def test_remote_browser_voice_session_mints_realtime_client_secret(monkeypatch) -> None:
    captured_session: dict = {}

    async def fake_describe_sandbox(sandbox_id):
        return SimpleNamespace(
            sandbox_id=sandbox_id,
            name="hobbes-test",
            state="started",
            organization_id="org-voice",
            labels={"hobbes_organization_id": "org-voice"},
            metadata={},
        )

    async def fake_get_remote_browser(**kwargs):
        return SimpleNamespace(
            session_id=kwargs["session_id"],
            sandbox_id=kwargs["sandbox_id"],
            organization_id=kwargs["organization_id"],
        )

    async def fake_create_client_secret(session_config):
        captured_session.update(session_config)
        return {"value": "ek_test_remote_voice", "expires_at": 1_765_000_000}

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "describe_sandbox",
        fake_describe_sandbox,
    )
    monkeypatch.setattr(
        daytona_router.remote_browser_store,
        "get",
        fake_get_remote_browser,
    )
    monkeypatch.setattr(
        daytona_router,
        "_create_openai_realtime_client_secret",
        fake_create_client_secret,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/sandbox-remote-voice/remote-browser/rb_test/voice/session",
        json={
            "organization_id": "org-voice",
            "instructions": "Use one action per utterance.",
            "policy": {
                "mode": "interactive",
                "allowed_actions": ["point", "scroll", "click", "click_at"],
                "blocked_text": ["Delete"],
            },
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["client_secret"]["value"] == "ek_test_remote_voice"
    assert payload["realtime_url"] == "https://api.openai.com/v1/realtime/calls"
    assert payload["session_id"] == "rb_test"
    tool_names = {tool["name"] for tool in payload["tools"]}
    assert tool_names == {"run_browser_action"}
    legacy_tool = next(tool for tool in payload["tools"] if tool["name"] == "run_browser_action")
    legacy_schema = legacy_tool["parameters"]
    assert legacy_schema["properties"]["mode"]["enum"] == ["direct_action", "demo_goal"]
    assert legacy_schema["properties"]["direct_action"]["properties"]["type"]["enum"] == ["scroll", "key", "type"]
    assert captured_session["type"] == "realtime"
    assert captured_session["model"] == "gpt-realtime-1.5"
    assert captured_session["tool_choice"] == "required"
    assert "call run_browser_action" in captured_session["instructions"]
    assert "mode=demo_goal" in captured_session["instructions"]


@pytest.mark.unit
def test_remote_browser_input_returns_fast_action_result(monkeypatch) -> None:
    class FakeRemoteBrowserSession:
        async def page_state(self, *, x: int, y: int) -> dict:
            raise AssertionError("manual input should not block on page-state verification")

        async def smart_click(self, x: int, y: int) -> dict:
            return {"ok": True, "type": "click", "x": x, "y": y}

    async def fake_describe_sandbox(sandbox_id):
        raise AssertionError("manual input should not call Daytona describe_sandbox")

    async def fake_get_remote_browser(**kwargs):
        return FakeRemoteBrowserSession()

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router.daytona_demo_service, "describe_sandbox", fake_describe_sandbox)
    monkeypatch.setattr(daytona_router.remote_browser_store, "get", fake_get_remote_browser)

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/sandbox-input/remote-browser/rb_test/input",
        json={
            "organization_id": "org-input",
            "type": "click",
            "x": 100,
            "y": 120,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["result"]["ok"] is True
    assert payload["result"]["x"] == 100
    assert payload["result"]["y"] == 120
    assert "verification" not in payload["result"]




@pytest.mark.unit
def test_target_wait_terminal_reason_detects_resolved_target() -> None:
    reason = remote_browser_agent._target_wait_terminal_reason(
        latest_event={"visible_text": "list with 607 items"},
        target_resolution={
            "intent": "target_ordinal_item",
            "resolved_target_id": "el_24",
            "candidate_count": 20,
        },
    )

    assert reason == "ready"


@pytest.mark.unit
def test_target_wait_terminal_reason_returns_none_without_resolved_target() -> None:
    reason = remote_browser_agent._target_wait_terminal_reason(
        latest_event={"visible_text": "no items yet"},
        target_resolution={
            "intent": "target_ordinal_item",
            "resolved_target_id": None,
            "candidate_count": 0,
        },
    )

    assert reason is None


@pytest.mark.unit
def test_decision_should_wait_for_unresolved_explicit_target() -> None:
    decision = AgentDecision(
        observation="Viewing list",
        rationale="No visible candidates were found.",
        narration="I cannot find the requested item.",
        candidates=[],
        selected_command=None,
        safety={
            "blocked": True,
            "reason": "explicit_target_not_found",
            "target_resolution": {
                "intent": "target_ordinal_item",
                "candidate_count": 0,
            },
        },
    )

    assert remote_browser_agent._decision_should_wait_for_candidates(decision) is True


@pytest.mark.unit
def test_agentic_target_resolution_requests_continuation() -> None:
    target_resolution = {
        "planner": "agentic",
        "intent": "tool_call",
        "tool": "click_candidate",
        "continue": True,
    }

    assert target_resolution.get("planner") in {"model", "agentic"}
    assert target_resolution.get("continue") is True


@pytest.mark.asyncio
async def test_stop_daytona_remote_browser_controller_invokes_exec_command(monkeypatch) -> None:
    captured: dict = {}

    async def fake_exec_command(sandbox_id, command, *, timeout, error_prefix):
        captured["sandbox_id"] = sandbox_id
        captured["command"] = command
        captured["timeout"] = timeout
        captured["error_prefix"] = error_prefix
        return ""

    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "exec_command",
        fake_exec_command,
    )

    await daytona_router._stop_daytona_remote_browser_controller(
        sandbox_id="sandbox-abc",
        session_id="rb_cleanup",
        port=9222,
    )

    assert captured["sandbox_id"] == "sandbox-abc"
    assert "--remote-debugging-port=9222" in captured["command"]
    assert "rb_cleanup" in captured["command"]
    assert "pkill" in captured["command"]
    assert captured["timeout"] == 15


@pytest.mark.asyncio
async def test_stop_daytona_remote_browser_controller_suppresses_errors(monkeypatch) -> None:
    async def failing_exec_command(*args, **kwargs):
        raise RuntimeError("sandbox unreachable")

    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "exec_command",
        failing_exec_command,
    )

    # Should NOT raise even though exec_command raises.
    await daytona_router._stop_daytona_remote_browser_controller(
        sandbox_id="sandbox-abc",
        session_id="rb_cleanup",
        port=9222,
    )


@pytest.mark.unit
def test_sandbox_input_controller_script_is_valid_python() -> None:
    compile(
        daytona_router._sandbox_input_controller_script(),
        "hobbes_sandbox_input_controller.py",
        "exec",
    )


@pytest.mark.asyncio
async def test_start_daytona_remote_browser_session_cleans_up_on_failure(monkeypatch) -> None:
    call_order: list[str] = []

    async def fake_describe_sandbox(sandbox_id):
        return SimpleNamespace(
            sandbox_id=sandbox_id,
            name="hobbes-test",
            state="started",
            organization_id="org-cleanup",
            labels={
                "hobbes_organization_id": "org-cleanup",
                "hobbes_demo_port": "5173",
            },
            metadata={},
        )

    async def fake_start_controller(**kwargs):
        call_order.append("start_controller")

    async def failing_create_preview(*args, **kwargs):
        call_order.append("create_preview")
        from daytona_demo.service import DaytonaSandboxError

        raise DaytonaSandboxError("preview not yet reachable")

    async def fake_stop_controller(**kwargs):
        call_order.append("stop_controller")

    async def unexpected_start_remote_cdp(**kwargs):
        call_order.append("start_remote_cdp")
        return SimpleNamespace(session_id=kwargs["session_id"])

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setenv("DAYTONA_REMOTE_BROWSER_RUNTIME", "daytona")
    monkeypatch.setattr(
        daytona_router,
        "_describe_sandbox_or_502",
        fake_describe_sandbox,
    )
    monkeypatch.setattr(
        daytona_router,
        "_start_daytona_remote_browser_controller",
        fake_start_controller,
    )
    monkeypatch.setattr(
        daytona_router,
        "_stop_daytona_remote_browser_controller",
        fake_stop_controller,
    )
    monkeypatch.setattr(
        daytona_router.daytona_demo_service,
        "create_preview",
        failing_create_preview,
    )
    monkeypatch.setattr(
        daytona_router.remote_browser_store,
        "start_remote_cdp",
        unexpected_start_remote_cdp,
    )

    app = FastAPI()
    app.include_router(daytona_router.router)
    client = TestClient(app)

    response = client.post(
        "/api/daytona/sandboxes/sandbox-cleanup/remote-browser/session",
        json={
            "organization_id": "org-cleanup",
            "url": "https://app.example.com",
            "width": 1280,
            "height": 900,
            "device_scale_factor": 1.0,
        },
    )

    assert response.status_code == 502
    # Controller started, preview attempted (and failed), then cleanup ran.
    assert call_order == ["start_controller", "create_preview", "stop_controller"]
