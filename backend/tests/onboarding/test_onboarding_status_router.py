"""Tests for the onboarding status endpoint that powers the sidebar checklist."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from onboarding.router import router

pytestmark = pytest.mark.unit

_ORG_ID = uuid.uuid4()
_OTHER_ORG = uuid.uuid4()
_USER_ID = uuid.uuid4()


def _fake_user(org_id=_ORG_ID):
    return SimpleNamespace(
        id=_USER_ID,
        email="u@example.com",
        display_name="Test",
        photo_url=None,
        timezone="UTC",
        current_organization_id=org_id,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        organizations=[{"organization_id": str(org_id)}],
    )


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _FakeSession:
    """Stub AsyncSession where execute() returns pre-seeded scalar values.

    The endpoint runs 5 existence queries in order:
      1. knowledge_assets  2. demo_studio  3. interview
      4. simulations       5. agent_conversation
    Pass a list of 5 booleans to control each result.
    """

    def __init__(self, flags=None):
        # Default: org has done nothing.
        self._flags = flags if flags is not None else [False] * 5
        self._call_idx = 0

    async def execute(self, stmt):
        if self._call_idx >= len(self._flags):
            raise AssertionError("Too many execute() calls")
        flag = self._flags[self._call_idx]
        self._call_idx += 1
        # Return a non-None id when "exists", None otherwise — matches
        # how the endpoint uses `result.scalar() is not None`.
        return _FakeResult(uuid.uuid4() if flag else None)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _build_app(user=None, session: _FakeSession | None = None):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: user or _fake_user()
    app.dependency_overrides[get_session] = lambda: session or _FakeSession()
    return app


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------

def test_forbidden_when_user_not_in_org():
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)
    resp = client.get(f"/api/onboarding/organizations/{_OTHER_ORG}/status")
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

def test_zero_state_returns_all_false():
    session = _FakeSession(flags=[False, False, False, False, False])
    app = _build_app(session=session)
    client = TestClient(app)

    resp = client.get(f"/api/onboarding/organizations/{_ORG_ID}/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["knowledge_assets_uploaded"] is False
    assert body["demo_studio_recorded"] is False
    assert body["interview_completed"] is False
    assert body["simulations_run"] is False
    assert body["agent_conversation_run"] is False
    assert body["total_completed"] == 0
    assert body["total_steps"] == 5
    assert body["all_complete"] is False


def test_all_complete_returns_celebration_state():
    session = _FakeSession(flags=[True, True, True, True, True])
    app = _build_app(session=session)
    client = TestClient(app)

    resp = client.get(f"/api/onboarding/organizations/{_ORG_ID}/status")
    assert resp.status_code == 200
    body = resp.json()
    assert all(
        body[k]
        for k in (
            "knowledge_assets_uploaded",
            "demo_studio_recorded",
            "interview_completed",
            "simulations_run",
            "agent_conversation_run",
        )
    )
    assert body["total_completed"] == 5
    assert body["all_complete"] is True


def test_partial_progress_counts_correctly():
    # Knowledge + interview done; everything else pending.
    session = _FakeSession(flags=[True, False, True, False, False])
    app = _build_app(session=session)
    client = TestClient(app)

    resp = client.get(f"/api/onboarding/organizations/{_ORG_ID}/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["knowledge_assets_uploaded"] is True
    assert body["demo_studio_recorded"] is False
    assert body["interview_completed"] is True
    assert body["simulations_run"] is False
    assert body["agent_conversation_run"] is False
    assert body["total_completed"] == 2
    assert body["all_complete"] is False
