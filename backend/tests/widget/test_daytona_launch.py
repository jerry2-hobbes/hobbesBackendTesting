from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

from daytona_demo.customer_recipe_registry import CustomerDemoRecipeNotFoundError
from daytona_demo import router as daytona_router
from widget import api as widget_api
from widget import daytona_launch


@pytest.mark.unit
def test_daytona_demo_bypass_is_disabled_in_prod(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")

    assert daytona_launch.daytona_demo_bypass_active() is False


@pytest.mark.unit
def test_daytona_demo_bypass_is_allowed_in_non_prod(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")

    assert daytona_launch.daytona_demo_bypass_active() is True


@pytest.mark.unit
def test_widget_org_allowlist_is_required_in_prod(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.delenv("DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS", raising=False)

    with pytest.raises(HTTPException) as exc_info:
        daytona_launch.ensure_daytona_widget_organization_allowed("org-a")

    assert exc_info.value.status_code == 403


@pytest.mark.unit
def test_widget_org_allowlist_allows_configured_prod_org(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS", "org-a,org-b")

    daytona_launch.ensure_daytona_widget_organization_allowed("org-b")


@pytest.mark.unit
def test_widget_org_allowlist_is_optional_in_non_prod(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.delenv("DAYTONA_WIDGET_ALLOWED_ORGANIZATION_IDS", raising=False)

    daytona_launch.ensure_daytona_widget_organization_allowed("org-a")


@pytest.mark.unit
def test_widget_recipe_routes_are_registered() -> None:
    route_paths = {route.path for route in widget_api.router.routes}

    assert "/api/widget/daytona/hobbes/launch" in route_paths
    assert "/api/widget/daytona/hobbes/launch-config" in route_paths
    assert "/api/widget/daytona/recipes/{recipe_id}/launch" in route_paths
    assert "/api/widget/daytona/recipes/{recipe_id}/launch-config" in route_paths


@pytest.mark.unit
def test_widget_sandbox_access_token_is_scoped(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", "test-widget-sandbox-secret")

    token, expires_at = daytona_launch.create_widget_daytona_sandbox_access_token(
        organization_id="org-a",
        sandbox_id="sandbox-a",
    )

    assert expires_at > 0
    payload = daytona_launch.verify_widget_daytona_sandbox_access_token(
        token,
        organization_id="org-a",
        sandbox_id="sandbox-a",
    )
    assert payload is not None
    assert payload["organization_id"] == "org-a"
    assert payload["sandbox_id"] == "sandbox-a"
    assert daytona_launch.verify_widget_daytona_sandbox_access_token(
        token,
        organization_id="org-b",
        sandbox_id="sandbox-a",
    ) is None
    assert daytona_launch.verify_widget_daytona_sandbox_access_token(
        token,
        organization_id="org-a",
        sandbox_id="sandbox-b",
    ) is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_daytona_routes_accept_scoped_widget_sandbox_token(monkeypatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-widget-sandbox-secret")
    token, _ = daytona_launch.create_widget_daytona_sandbox_access_token(
        organization_id="org-a",
        sandbox_id="sandbox-a",
    )
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/daytona/sandboxes/sandbox-a/remote-browser/session",
            "headers": [],
            "query_string": b"",
            "path_params": {"sandbox_id": "sandbox-a"},
        }
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    current_user = await daytona_router.get_daytona_demo_user(request, credentials)

    assert current_user is None
    daytona_router._ensure_org_access(None, "org-a")
    with pytest.raises(HTTPException):
        daytona_router._ensure_org_access(None, "org-b")
    daytona_router._widget_sandbox_access_payload.set(None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_widget_daytona_launch_response_includes_timing(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        assert kwargs["snapshot_id"] == "hobbes-prepared-snapshot"
        assert kwargs["skip_setup_when_snapshot"] is True
        assert kwargs["file_overlays"] == []
        assert kwargs["name"] == "hobbes-widget-abcdef1234"
        sandbox = SimpleNamespace(
            sandbox_id="sandbox-fast",
            metadata={
                "timing": {
                    "sandbox_create_seconds": 7.25,
                    "clone_seconds": 0,
                    "setup_seconds": 0,
                    "snapshot_setup_seconds": 1.1,
                    "service_start_seconds": 0.4,
                    "service_readiness_seconds": 3.2,
                    "preview_create_seconds": 0.3,
                    "total_seconds": 12.25,
                },
            },
        )
        preview = SimpleNamespace(
            url="https://5173-sandbox-fast.daytona.test",
            expires_in_seconds=3600,
            service_name="frontend",
            port=5173,
        )
        return sandbox, [preview]

    monkeypatch.setenv("DAYTONA_HOBBES_SNAPSHOT_ID", "hobbes-prepared-snapshot")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-widget-sandbox-secret")
    monkeypatch.delenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", raising=False)
    monkeypatch.setattr(daytona_launch, "uuid4", lambda: SimpleNamespace(hex="abcdef1234567890"))
    monkeypatch.setattr(
        daytona_launch.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    response = await daytona_launch._launch_hobbes_widget_sandbox(
        daytona_launch.WidgetDaytonaLaunchRequest(
            organization_id="e8520687-c73b-4331-a6c1-e2fc534cdc20",
        )
    )

    assert response.launch_mode == "prepared_snapshot"
    assert response.sandbox_access_token
    assert response.sandbox_access_token_expires_at > 0
    assert response.setup_skipped is True
    assert response.timing["service_readiness_seconds"] == 3.2
    assert response.phase_timings == [
        {"key": "sandbox_create", "label": "Create sandbox", "seconds": 7.25},
        {"key": "clone", "label": "Clone repositories", "seconds": 0},
        {"key": "setup", "label": "Run setup", "seconds": 0},
        {"key": "snapshot_setup", "label": "Run snapshot setup", "seconds": 1.1},
        {"key": "service_start", "label": "Start services", "seconds": 0.4},
        {"key": "service_readiness", "label": "Wait for services", "seconds": 3.2},
        {"key": "preview_create", "label": "Create preview URL", "seconds": 0.3},
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generic_widget_recipe_launch_route_uses_path_recipe_id(monkeypatch) -> None:
    captured: dict = {}

    async def fake_validate(request, *, session):
        captured["validated_org"] = request.organization_id
        captured["session"] = session

    async def fake_launch_widget_recipe_sandbox_deduped(*, recipe_id, request):
        captured["recipe_id"] = recipe_id
        captured["request"] = request
        return daytona_launch.WidgetDaytonaLaunchResponse(
            organization_id=request.organization_id,
            sandbox_id="sandbox-generic-widget",
            preview_url="https://5173-widget-generic.daytona.test",
            sandbox_access_token="token",
            sandbox_access_token_expires_at=123,
            launch_mode="prepared_snapshot",
            snapshot_id="hobbes-prepared-snapshot",
            setup_skipped=True,
            elapsed_seconds=1.25,
        )

    monkeypatch.setattr(widget_api, "_validate_widget_daytona_launch_request", fake_validate)
    monkeypatch.setattr(
        widget_api,
        "launch_widget_recipe_sandbox_deduped",
        fake_launch_widget_recipe_sandbox_deduped,
    )

    response = await widget_api.launch_widget_recipe_sandbox(
        "hobbes",
        daytona_launch.WidgetDaytonaLaunchOptions(organization_id="org-a"),
        session=SimpleNamespace(name="session"),
    )

    assert response.sandbox_id == "sandbox-generic-widget"
    assert captured["recipe_id"] == "hobbes"
    assert captured["validated_org"] == "org-a"
    assert isinstance(captured["request"], daytona_launch.WidgetDaytonaLaunchOptions)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generic_widget_recipe_launch_route_rejects_unknown_recipe(monkeypatch) -> None:
    async def fake_validate(request, *, session):
        return None

    async def fake_launch_widget_recipe_sandbox_deduped(*, recipe_id, request):
        raise CustomerDemoRecipeNotFoundError(
            f"Unknown customer demo recipe '{recipe_id}'. Registered recipes: hobbes."
        )

    monkeypatch.setattr(widget_api, "_validate_widget_daytona_launch_request", fake_validate)
    monkeypatch.setattr(
        widget_api,
        "launch_widget_recipe_sandbox_deduped",
        fake_launch_widget_recipe_sandbox_deduped,
    )

    with pytest.raises(HTTPException) as exc_info:
        await widget_api.launch_widget_recipe_sandbox(
            "acme",
            daytona_launch.WidgetDaytonaLaunchOptions(organization_id="org-a"),
            session=SimpleNamespace(),
        )

    assert exc_info.value.status_code == 404
    assert "Unknown customer demo recipe 'acme'" in exc_info.value.detail


@pytest.mark.unit
def test_widget_recipe_launch_config_resolves_registered_recipe(monkeypatch) -> None:
    monkeypatch.setenv("DAYTONA_HOBBES_SNAPSHOT_ID", "hobbes-prepared-snapshot")

    response = daytona_launch.widget_recipe_launch_config_response("hobbes")

    assert response.launch_mode == "prepared_snapshot"
    assert response.snapshot_id == "hobbes-prepared-snapshot"
    assert response.setup_skipped is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_widget_recipe_launch_config_route_rejects_unknown_recipe() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await widget_api.get_widget_recipe_launch_config("acme")

    assert exc_info.value.status_code == 404
    assert "Unknown customer demo recipe 'acme'" in exc_info.value.detail


@pytest.mark.unit
@pytest.mark.asyncio
async def test_widget_daytona_base_snapshot_keeps_setup_enabled(monkeypatch) -> None:
    async def fake_launch_from_config(**kwargs):
        assert kwargs["snapshot_id"] == "hobbes-base-snapshot"
        assert kwargs["skip_setup_when_snapshot"] is False
        assert kwargs["file_overlays"]
        assert kwargs["name"].startswith("hobbes-widget-")
        assert kwargs["name"] != "hobbes-recipe-demo"
        sandbox = SimpleNamespace(sandbox_id="sandbox-base", metadata={"timing": {"setup_seconds": 42.0}})
        preview = SimpleNamespace(
            url="https://5173-sandbox-base.daytona.test",
            expires_in_seconds=3600,
            service_name="frontend",
            port=5173,
        )
        return sandbox, [preview]

    monkeypatch.delenv("DAYTONA_HOBBES_SNAPSHOT_ID", raising=False)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-widget-sandbox-secret")
    monkeypatch.setenv("DAYTONA_HOBBES_BASE_SNAPSHOT_ID", "hobbes-base-snapshot")
    monkeypatch.setenv("DAYTONA_HOBBES_GITHUB_TOKEN", "github-token")
    monkeypatch.setattr(
        daytona_launch.daytona_demo_service,
        "launch_from_config",
        fake_launch_from_config,
    )

    response = await daytona_launch._launch_hobbes_widget_sandbox(
        daytona_launch.WidgetDaytonaLaunchRequest(
            organization_id="e8520687-c73b-4331-a6c1-e2fc534cdc20",
        )
    )

    assert response.launch_mode == "base_snapshot"
    assert response.setup_skipped is False
    assert response.phase_timings == [
        {"key": "setup", "label": "Run setup", "seconds": 42.0},
    ]
