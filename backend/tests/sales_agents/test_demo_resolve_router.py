from __future__ import annotations

import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.session_dependency import get_session
from sales_agents.router import router

pytestmark = pytest.mark.unit


class _FakeSession:
    async def commit(self):
        pass

    async def rollback(self):
        pass


def _build_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = _FakeSession
    return app


def test_demo_resolve_route_prefers_static_path(monkeypatch):
    sales_agents_router_module = importlib.import_module("sales_agents.router")

    async def _fake_resolve_demo(session, *, slug=None, domain=None):
        assert slug is None
        assert domain == "demo.acme.com"
        return {
            "organization_id": "org-123",
            "prompt_label": "production",
        }

    monkeypatch.setattr(sales_agents_router_module, "_resolve_demo", _fake_resolve_demo)

    client = TestClient(_build_app())
    response = client.get("/api/organizations/demo/resolve", params={"domain": "demo.acme.com"})

    assert response.status_code == 200
    assert response.json() == {
        "organization_id": "org-123",
        "prompt_label": "production",
    }


def test_demo_resolve_requires_slug_or_domain():
    client = TestClient(_build_app())
    response = client.get("/api/organizations/demo/resolve")

    assert response.status_code == 400
    assert "Either slug or domain is required" in response.json()["detail"]
