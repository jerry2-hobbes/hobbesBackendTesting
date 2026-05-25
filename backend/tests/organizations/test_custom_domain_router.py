from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from organizations.router import router

pytestmark = pytest.mark.unit

_ORG_ID = uuid.uuid4()
_USER_ID = uuid.uuid4()


def _fake_user():
    return SimpleNamespace(
        id=_USER_ID,
        email="u@example.com",
        display_name="Test",
        photo_url=None,
        timezone="UTC",
        current_organization_id=_ORG_ID,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        organizations=[{"organization_id": str(_ORG_ID)}],
    )


class _FakeSession:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def flush(self):
        pass


def _build_app():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_session] = _FakeSession
    return app


def test_get_custom_domain_returns_state(monkeypatch):
    async def _fake_get_custom_domain(self, organization_id, user_id, *, force_refresh=False):
        assert force_refresh is False
        return {
            "custom_domain": {
                "domain": "demo.acme.com",
                "status": "pending",
                "cloudflare_status": "pending_initial_verification",
                "failure_reason": None,
                "last_checked_at": "2026-03-22T00:00:00+00:00",
                "created_at": "2026-03-22T00:00:00+00:00",
                "updated_at": "2026-03-22T00:00:00+00:00",
            },
            "dns_target": "custom.hihobbes.com",
        }

    monkeypatch.setattr("organizations.router.CustomDomainService.get_custom_domain", _fake_get_custom_domain)

    client = TestClient(_build_app())
    response = client.get(f"/api/organizations/{_ORG_ID}/custom-domain")

    assert response.status_code == 200
    payload = response.json()
    assert payload["custom_domain"]["domain"] == "demo.acme.com"
    assert payload["dns_target"] == "custom.hihobbes.com"


def test_create_custom_domain_conflict(monkeypatch):
    async def _fake_create_custom_domain(self, organization_id, user_id, domain):
        raise ValueError("This organization already has a custom domain. Delete it before adding a new one.")

    monkeypatch.setattr("organizations.router.CustomDomainService.create_custom_domain", _fake_create_custom_domain)

    client = TestClient(_build_app())
    response = client.post(
        f"/api/organizations/{_ORG_ID}/custom-domain",
        json={"domain": "demo.acme.com"},
    )

    assert response.status_code == 409


def test_delete_custom_domain_returns_success(monkeypatch):
    async def _fake_delete_custom_domain(self, organization_id, user_id):
        return {"success": True}

    monkeypatch.setattr("organizations.router.CustomDomainService.delete_custom_domain", _fake_delete_custom_domain)

    client = TestClient(_build_app())
    response = client.delete(f"/api/organizations/{_ORG_ID}/custom-domain")

    assert response.status_code == 200
    assert response.json() == {"success": True}
