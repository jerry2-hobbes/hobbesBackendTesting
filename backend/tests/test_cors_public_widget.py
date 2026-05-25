"""Tests for the public widget CORS middleware.

Validates that widget endpoints embedded on third-party customer sites (e.g.
salonscale.com) receive permissive CORS headers, while the strict global CORS
allowlist still applies to every other route.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from cors_public_widget import PublicWidgetCORSMiddleware


def _make_app() -> FastAPI:
    """Build a FastAPI app with the same middleware ordering as production."""
    app = FastAPI()

    @app.get("/api/organizations/{org_id}/sales-agent/widget-config")
    async def widget_config(org_id: str) -> dict[str, str]:
        return {"org_id": org_id}

    @app.get("/api/organizations/demo/resolve")
    async def demo_resolve() -> dict[str, str]:
        return {"organization_id": "abc"}

    @app.post("/api/phone/browser/calls/start")
    async def start_call() -> dict[str, str]:
        return {"call_id": "call-1"}

    @app.get("/api/users/me")
    async def users_me() -> dict[str, str]:
        return {"user": "me"}

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://app.hihobbes.com"],
        allow_origin_regex=r"^https://([a-zA-Z0-9-]+\.)*hihobbes\.com$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(PublicWidgetCORSMiddleware)

    return app


def test_widget_config_preflight_from_third_party_origin_allowed() -> None:
    """Preflight from a customer site must succeed even though the origin is
    not in the strict allowlist."""
    client = TestClient(_make_app())

    response = client.options(
        "/api/organizations/abc-123/sales-agent/widget-config",
        headers={
            "Origin": "https://www.salonscale.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://www.salonscale.com"
    assert "GET" in response.headers["access-control-allow-methods"]
    assert "access-control-allow-credentials" not in response.headers


def test_widget_config_get_from_third_party_origin_returns_cors_headers() -> None:
    client = TestClient(_make_app())

    response = client.get(
        "/api/organizations/abc-123/sales-agent/widget-config",
        headers={"Origin": "https://www.salonscale.com"},
    )

    assert response.status_code == 200
    assert response.json() == {"org_id": "abc-123"}
    assert response.headers["access-control-allow-origin"] == "https://www.salonscale.com"
    # Public endpoints must not advertise credentials - that combination is
    # rejected by browsers and is the misconfiguration the strict CORS policy
    # exists to prevent.
    assert "access-control-allow-credentials" not in response.headers
    assert "Origin" in response.headers.get("vary", "")


def test_demo_resolve_from_third_party_origin_allowed() -> None:
    client = TestClient(_make_app())

    response = client.get(
        "/api/organizations/demo/resolve",
        params={"domain": "salonscale.com"},
        headers={"Origin": "https://www.salonscale.com"},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://www.salonscale.com"


def test_phone_browser_call_start_preflight_from_third_party_origin_allowed() -> None:
    client = TestClient(_make_app())

    response = client.options(
        "/api/phone/browser/calls/start",
        headers={
            "Origin": "https://www.salonscale.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://www.salonscale.com"


def test_non_widget_path_still_blocked_for_third_party_origin() -> None:
    """Authenticated routes must keep their strict CORS allowlist."""
    client = TestClient(_make_app())

    response = client.options(
        "/api/users/me",
        headers={
            "Origin": "https://www.salonscale.com",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 400


def test_hihobbes_origin_still_allowed_on_widget_path() -> None:
    """The existing first-party origin contract must be preserved."""
    client = TestClient(_make_app())

    response = client.get(
        "/api/organizations/abc-123/sales-agent/widget-config",
        headers={"Origin": "https://app.hihobbes.com"},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://app.hihobbes.com"


def test_request_without_origin_passes_through() -> None:
    client = TestClient(_make_app())

    response = client.get("/api/organizations/abc-123/sales-agent/widget-config")

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
