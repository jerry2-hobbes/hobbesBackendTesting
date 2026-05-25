"""Tests for prompt versions API router."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from prompt_versions.router import (
    router,
    _status_from_labels,
    _strip_auto_labels,
    _generate_staging_slug,
    _build_live_labels,
)

pytestmark = pytest.mark.unit

_ORG_ID = uuid.uuid4()
_OTHER_ORG = uuid.uuid4()
_USER_ID = uuid.uuid4()


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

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


class _FakeSession:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def flush(self):
        pass


def _build_app(user=None):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: user or _fake_user()
    app.dependency_overrides[get_session] = _FakeSession
    return app


class _FakeMemberRepo:
    """Stub for OrganizationMemberRepository."""

    def __init__(self, is_member: bool = True):
        self._is_member = is_member

    async def is_user_organization_member(self, **kw):
        return self._is_member


class _FakePromptService:
    """Stub for PromptService."""

    def __init__(self, prompt_name: str | None = "sales_agent_full_acme_org_abc"):
        self._prompt_name = prompt_name

    def find_org_prompt_name(self, org_id: str) -> str | None:
        return self._prompt_name

    def parse_sections(self, prompt_text: str) -> list:
        """Minimal parser: splits on '## ' headers into fake section objects."""
        import re
        sections = []
        for match in re.finditer(r"^## (.+)", prompt_text, re.MULTILINE):
            name = match.group(1).strip().upper().replace(" ", "_")
            header = match.group(0).strip()
            # content = everything from this header to next header or end
            start = match.end()
            next_match = re.search(r"^## ", prompt_text[start:], re.MULTILINE)
            content = prompt_text[start:start + next_match.start()].strip() if next_match else prompt_text[start:].strip()
            sections.append(SimpleNamespace(name=name, header=header, content=content))
        return sections


# ---------------------------------------------------------------------------
# Tests — _status_from_labels helper
# ---------------------------------------------------------------------------

def test_status_from_labels_production():
    assert _status_from_labels(["production", "staging"]) == "live"


def test_status_from_labels_staging():
    assert _status_from_labels(["staging"]) == "staging"


def test_status_from_labels_draft():
    assert _status_from_labels([]) == "draft"


def test_status_from_labels_draft_with_custom_labels():
    assert _status_from_labels(["voice-agent", "org-specific"]) == "draft"


def test_status_from_labels_production_takes_priority():
    assert _status_from_labels(["staging", "production", "latest"]) == "live"


# ---------------------------------------------------------------------------
# Tests — _strip_auto_labels helper
# ---------------------------------------------------------------------------

def test_strip_auto_labels_removes_latest():
    result = _strip_auto_labels(["production", "latest", "staging"])
    assert "latest" not in result
    assert "production" in result
    assert "staging" in result


def test_strip_auto_labels_no_auto_labels():
    result = _strip_auto_labels(["production", "staging"])
    assert result == ["production", "staging"]


def test_strip_auto_labels_empty():
    assert _strip_auto_labels([]) == []


# ---------------------------------------------------------------------------
# Tests — _generate_staging_slug helper
# ---------------------------------------------------------------------------

def test_generate_staging_slug_length():
    slug = _generate_staging_slug()
    assert len(slug) == 8


def test_generate_staging_slug_alphanumeric():
    slug = _generate_staging_slug()
    assert slug.isalnum()
    assert slug.islower()


def test_generate_staging_slug_unique():
    slugs = {_generate_staging_slug() for _ in range(20)}
    assert len(slugs) > 1  # Very unlikely to get all identical


def test_build_live_labels():
    result = _build_live_labels(_ORG_ID)
    assert result == [
        "production",
        "voice-agent",
        "org-specific",
        f"org-{_ORG_ID.hex[:12].lower()}",
    ]


# ---------------------------------------------------------------------------
# Tests — list_versions endpoint
# ---------------------------------------------------------------------------

def test_list_versions_invalid_org_id():
    app = _build_app()
    client = TestClient(app)

    resp = client.get("/api/prompt-versions/not-a-uuid/versions")
    assert resp.status_code == 400
    assert "Invalid organization ID" in resp.json()["detail"]


def test_list_versions_no_prompt_returns_empty(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name=None),
    )
    monkeypatch.setattr("prompt_versions.router.demo_mode_enabled", lambda: False)

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")
    assert resp.status_code == 200
    data = resp.json()
    assert data["prompt_name"] is None
    assert data["versions"] == []


def test_list_versions_no_prompt_returns_demo_metadata(monkeypatch):
    prompt_name = "sales_agent_full_hobbes_default_organization_demo"

    class _FakeScalars:
        def all(self):
            return [
                SimpleNamespace(
                    version=4,
                    source_type="demo_staging",
                    organization_id=_ORG_ID,
                    prompt_name=prompt_name,
                    created_at=datetime(2026, 5, 5, tzinfo=timezone.utc),
                    updated_at=datetime(2026, 5, 6, tzinfo=timezone.utc),
                    created_by_user_id=None,
                    created_by="Hobbes Demo",
                    summary="Adds agent version controls and safer handoff guidance.",
                    full_summary="Version 4 expands the agent versioning demo surface.",
                ),
                SimpleNamespace(
                    version=3,
                    source_type="demo_production",
                    organization_id=_ORG_ID,
                    prompt_name=prompt_name,
                    created_at=datetime(2026, 5, 3, tzinfo=timezone.utc),
                    updated_at=datetime(2026, 5, 4, tzinfo=timezone.utc),
                    created_by_user_id=None,
                    created_by="Hobbes Demo",
                    summary="Current live agent behavior.",
                    full_summary="Version 3 is the active live baseline.",
                ),
            ]

    class _FakeResult:
        def scalars(self):
            return _FakeScalars()

    class _FakeDemoSession(_FakeSession):
        async def execute(self, _stmt):
            return _FakeResult()

    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name=None),
    )
    monkeypatch.setattr("prompt_versions.router.demo_mode_enabled", lambda: True)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()
    app.dependency_overrides[get_session] = _FakeDemoSession
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")

    assert resp.status_code == 200
    data = resp.json()
    assert data["prompt_name"] == prompt_name
    assert [version["version"] for version in data["versions"]] == [4, 3]
    assert data["versions"][0]["status"] == "staging"
    assert data["versions"][1]["status"] == "live"
    assert data["versions"][0]["summary"] == (
        "Adds agent version controls and safer handoff guidance."
    )


def test_list_versions_access_denied(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=False),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")
    assert resp.status_code == 403


def test_list_versions_empty_langfuse_data(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(data=[])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")
    assert resp.status_code == 200
    data = resp.json()
    assert data["prompt_name"] == "test_prompt"
    assert data["versions"] == []


def test_list_versions_returns_sorted_versions(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    # Mock Langfuse client
    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )

    def _mock_get_version(prompt_name, version):
        label_map = {
            1: ["production"],
            2: ["staging"],
            3: [],
        }
        return SimpleNamespace(
            labels=label_map[version],
            createdAt="2026-03-01T00:00:00Z",
            updatedAt="2026-03-02T00:00:00Z",
            createdBy="API",
        )

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")
    assert resp.status_code == 200
    data = resp.json()

    versions = data["versions"]
    assert len(versions) == 3
    # Sorted descending by version number
    assert versions[0]["version"] == 3
    assert versions[1]["version"] == 2
    assert versions[2]["version"] == 1
    # Status derivation
    assert versions[0]["status"] == "draft"
    assert versions[1]["status"] == "staging"
    assert versions[2]["status"] == "live"


def test_list_versions_enriches_with_prompt_version_metadata(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[3])]
    )
    fake_client.api.prompts.get.return_value = SimpleNamespace(
        labels=["staging"],
        createdAt="2026-03-01T00:00:00Z",
        updatedAt="2026-03-02T00:00:00Z",
        createdBy="API",
    )
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    async def _fake_load_version_metadata_map(**kwargs):
        return {
            3: SimpleNamespace(
                created_by_user_id=uuid.UUID("00000000-0000-0000-0000-000000000321"),
                created_by="Chirag",
                summary="Refined greeting for outbound buyers and clearer opener phrasing",
                full_summary="This version updates the intro to be more direct for outbound buyers while keeping qualification behavior unchanged.",
            )
        }

    monkeypatch.setattr(
        "prompt_versions.router._load_version_metadata_map",
        _fake_load_version_metadata_map,
    )
    fake_creator = SimpleNamespace(
        id=uuid.UUID("00000000-0000-0000-0000-000000000321"),
        photo_url="https://example.com/avatar.png",
    )

    async def _fake_load_user_map(**kwargs):
        return {fake_creator.id: fake_creator}

    monkeypatch.setattr(
        "prompt_versions.router._load_user_map",
        _fake_load_user_map,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions")
    assert resp.status_code == 200
    version = resp.json()["versions"][0]
    assert version["created_by_user_id"] == "00000000-0000-0000-0000-000000000321"
    assert version["created_by"] == "Chirag"
    assert version["created_by_avatar_url"] == "https://example.com/avatar.png"
    assert version["summary"] == "Refined greeting for outbound buyers and clearer opener phrasing"
    assert (
        version["full_summary"]
        == "This version updates the intro to be more direct for outbound buyers while keeping qualification behavior unchanged."
    )


# ---------------------------------------------------------------------------
# Tests — get_version_diff endpoint
# ---------------------------------------------------------------------------

def test_diff_invalid_org_id():
    app = _build_app()
    client = TestClient(app)

    resp = client.get("/api/prompt-versions/not-a-uuid/versions/1/diff")
    assert resp.status_code == 400


def test_diff_access_denied(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=False),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff")
    assert resp.status_code == 403


def test_diff_no_prompt(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name=None),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff")
    assert resp.status_code == 404


def test_diff_version_not_found(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/99/diff")
    assert resp.status_code == 404
    assert "Version 99 not found" in resp.json()["detail"]


def test_diff_latest_version(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )
    fake_client.api.prompts.get.return_value = SimpleNamespace(
        labels=["production"],
    )
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/3/diff")
    assert resp.status_code == 200
    data = resp.json()
    assert data["is_latest"] is True
    assert data["base_version"] == 3
    assert data["compare_version"] == 3
    assert data["base_text"] == ""
    assert data["compare_text"] == ""


def test_diff_normal(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )

    def _mock_get(prompt_name, version):
        texts = {
            1: "## BASE INSTRUCTION\nVersion 1 text",
            2: "## BASE INSTRUCTION\nVersion 2 text",
        }
        label_map = {1: ["staging"], 2: ["production"]}
        return SimpleNamespace(
            prompt=texts.get(version, ""),
            labels=label_map.get(version, []),
        )

    fake_client.api.prompts.get.side_effect = _mock_get
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff")
    assert resp.status_code == 200
    data = resp.json()
    assert data["base_version"] == 1
    assert data["compare_version"] == 2
    assert data["base_status"] == "staging"
    assert data["compare_status"] == "live"
    assert "Version 1" in data["base_text"]
    assert "Version 2" in data["compare_text"]
    assert data["is_latest"] is False
    assert data["is_first_version"] is True


def test_diff_first_version_flag(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )

    def _mock_get(prompt_name, version):
        return SimpleNamespace(prompt="text", labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    # Version 2 is not the first version
    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/2/diff")
    assert resp.status_code == 200
    assert resp.json()["is_first_version"] is False

    # Version 1 is the first version
    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff")
    assert resp.status_code == 200
    assert resp.json()["is_first_version"] is True


def test_diff_langfuse_failure(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.side_effect = RuntimeError("Langfuse unavailable")
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff")
    assert resp.status_code == 502


# ---------------------------------------------------------------------------
# Tests — transition_version endpoint
# ---------------------------------------------------------------------------

def test_transition_invalid_org_id():
    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        "/api/prompt-versions/not-a-uuid/versions/transition",
        json={"version": 1, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 400


def test_transition_invalid_action(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "invalid_action"},
    )
    assert resp.status_code == 400
    assert "Invalid action" in resp.json()["detail"]


def test_transition_no_prompt(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name=None),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 404


def test_transition_version_not_found(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2])]
    )

    def _mock_get_version(prompt_name, version):
        return SimpleNamespace(labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 99, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 404
    assert "Version 99 not found" in resp.json()["detail"]


def test_transition_deploy_to_staging(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2])]
    )

    def _mock_get_version(prompt_name, version):
        return SimpleNamespace(labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    # Stub SalesAgentRepository so staging_slug logic doesn't hit DB
    class _FakeSalesAgentRepo:
        def __init__(self, session):
            pass
        async def get_by_organization_id(self, org_id):
            return SimpleNamespace(staging_slug="existing_slug")

    monkeypatch.setattr(
        "prompt_versions.router.SalesAgentRepository",
        _FakeSalesAgentRepo,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 2, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["new_status"] == "staging"
    assert "deployed to staging" in data["message"]

    # Verify update_prompt was called with staging label
    fake_client.update_prompt.assert_called_once()
    call_kwargs = fake_client.update_prompt.call_args
    assert "staging" in call_kwargs.kwargs.get("new_labels", call_kwargs[1].get("new_labels", []))


def test_transition_publish_to_live(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2])]
    )

    def _mock_get_version(prompt_name, version):
        return SimpleNamespace(labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )
    shared_langfuse = SimpleNamespace(clear_prompt_cache=MagicMock())
    monkeypatch.setattr(
        "services.langfuse_service._get_langfuse",
        lambda: shared_langfuse,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "publish_to_live"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["new_status"] == "live"
    assert "published to live" in data["message"]

    # Verify update_prompt was called with the canonical live labels
    fake_client.update_prompt.assert_called_once()
    call_kwargs = fake_client.update_prompt.call_args
    assert call_kwargs.kwargs.get("new_labels", call_kwargs[1].get("new_labels", [])) == [
        "production",
        "voice-agent",
        "org-specific",
        f"org-{_ORG_ID.hex[:12].lower()}",
    ]
    shared_langfuse.clear_prompt_cache.assert_called_once()


def test_transition_publish_to_live_replaces_existing_custom_labels(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2])]
    )

    def _mock_get_version(prompt_name, version):
        if version == 1:
            return SimpleNamespace(labels=["staging", "latest", "ab-passed"])
        return SimpleNamespace(labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )
    monkeypatch.setattr(
        "services.langfuse_service._get_langfuse",
        lambda: None,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "publish_to_live"},
    )
    assert resp.status_code == 200

    call_kwargs = fake_client.update_prompt.call_args
    assert call_kwargs.kwargs.get("new_labels", call_kwargs[1].get("new_labels", [])) == [
        "production",
        "voice-agent",
        "org-specific",
        f"org-{_ORG_ID.hex[:12].lower()}",
    ]


def test_transition_publish_to_live_moves_staging_to_previous_live(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[29, 32])]
    )

    def _mock_get_version(prompt_name, version):
        if version == 29:
            return SimpleNamespace(labels=["staging"])
        if version == 32:
            return SimpleNamespace(
                labels=[
                    "production",
                    "voice-agent",
                    "org-specific",
                    f"org-{_ORG_ID.hex[:12].lower()}",
                    "latest",
                ]
            )
        return SimpleNamespace(labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get_version
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )
    shared_langfuse = SimpleNamespace(clear_prompt_cache=MagicMock())
    monkeypatch.setattr(
        "services.langfuse_service._get_langfuse",
        lambda: shared_langfuse,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 29, "action": "publish_to_live"},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is True

    assert fake_client.update_prompt.call_count == 2
    first_call = fake_client.update_prompt.call_args_list[0]
    second_call = fake_client.update_prompt.call_args_list[1]

    assert first_call.kwargs == {
        "name": "test_prompt",
        "version": 29,
        "new_labels": [
            "production",
            "voice-agent",
            "org-specific",
            f"org-{_ORG_ID.hex[:12].lower()}",
        ],
    }
    assert second_call.kwargs == {
        "name": "test_prompt",
        "version": 32,
        "new_labels": ["staging"],
    }
    shared_langfuse.clear_prompt_cache.assert_called_once()


def test_transition_publish_to_live_succeeds_when_cache_clear_unavailable(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1])]
    )
    fake_client.api.prompts.get.return_value = SimpleNamespace(labels=[])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )
    monkeypatch.setattr(
        "services.langfuse_service._get_langfuse",
        lambda: SimpleNamespace(),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "publish_to_live"},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is True


def test_transition_deploy_staging_generates_slug_when_missing(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1])]
    )
    fake_client.api.prompts.get.return_value = SimpleNamespace(labels=[])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    # Agent with no staging_slug
    agent = SimpleNamespace(staging_slug=None)

    class _FakeSalesAgentRepo:
        def __init__(self, session):
            pass
        async def get_by_organization_id(self, org_id):
            return agent

    monkeypatch.setattr(
        "prompt_versions.router.SalesAgentRepository",
        _FakeSalesAgentRepo,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 200
    # Agent should now have a staging_slug assigned
    assert agent.staging_slug is not None
    assert len(agent.staging_slug) == 8


def test_transition_access_denied(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=False),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.post(
        f"/api/prompt-versions/{_ORG_ID}/versions/transition",
        json={"version": 1, "action": "deploy_to_staging"},
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Tests — get_version_diff with compare_to
# ---------------------------------------------------------------------------

def test_diff_compare_to_valid_pair(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )

    def _mock_get(prompt_name, version):
        texts = {1: "Version 1 text", 3: "Version 3 text"}
        label_map = {1: ["production"], 3: []}
        return SimpleNamespace(
            prompt=texts.get(version, ""),
            labels=label_map.get(version, []),
        )

    fake_client.api.prompts.get.side_effect = _mock_get
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff?compare_to=3")
    assert resp.status_code == 200
    data = resp.json()
    assert data["base_version"] == 1
    assert data["compare_version"] == 3
    assert data["base_status"] == "live"
    assert data["compare_status"] == "draft"
    assert "Version 1" in data["base_text"]
    assert "Version 3" in data["compare_text"]


def test_diff_compare_to_normalizes_order(monkeypatch):
    """When version > compare_to, the endpoint should swap them so base is always the lower version."""
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )

    def _mock_get(prompt_name, version):
        return SimpleNamespace(prompt=f"v{version} text", labels=[])

    fake_client.api.prompts.get.side_effect = _mock_get
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    # Pass higher version as path param, lower as compare_to — should normalize
    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/3/diff?compare_to=1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["base_version"] == 1
    assert data["compare_version"] == 3


def test_diff_compare_to_not_found(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.list.return_value = SimpleNamespace(
        data=[SimpleNamespace(versions=[1, 2, 3])]
    )
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.get(f"/api/prompt-versions/{_ORG_ID}/versions/1/diff?compare_to=99")
    assert resp.status_code == 404
    assert "Version 99 not found" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Tests — delete_version endpoint
# ---------------------------------------------------------------------------

def test_delete_invalid_org_id():
    app = _build_app()
    client = TestClient(app)

    resp = client.delete("/api/prompt-versions/not-a-uuid/versions/1")
    assert resp.status_code == 400


def test_delete_access_denied(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=False),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/1")
    assert resp.status_code == 403


def test_delete_no_prompt(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name=None),
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/1")
    assert resp.status_code == 404


def test_delete_version_not_found(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.get.side_effect = Exception("Not found")
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/99")
    assert resp.status_code == 404
    assert "Version 99 not found" in resp.json()["detail"]


def test_delete_live_version_rejected(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.get.return_value = SimpleNamespace(labels=["production"])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/1")
    assert resp.status_code == 400
    assert "Cannot delete" in resp.json()["detail"]
    assert "live" in resp.json()["detail"]


def test_delete_staging_version_rejected(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.get.return_value = SimpleNamespace(labels=["staging"])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/2")
    assert resp.status_code == 400
    assert "Cannot delete" in resp.json()["detail"]
    assert "staging" in resp.json()["detail"]


def test_delete_draft_version_success(monkeypatch):
    monkeypatch.setattr(
        "prompt_versions.router.OrganizationMemberRepository",
        lambda session: _FakeMemberRepo(is_member=True),
    )
    monkeypatch.setattr(
        "prompt_versions.router.PromptService",
        lambda: _FakePromptService(prompt_name="test_prompt"),
    )

    fake_client = MagicMock()
    fake_client.api.prompts.get.return_value = SimpleNamespace(labels=[])
    monkeypatch.setattr(
        "prompt_versions.router._get_langfuse_client",
        lambda: fake_client,
    )

    app = _build_app()
    client = TestClient(app)

    resp = client.delete(f"/api/prompt-versions/{_ORG_ID}/versions/3")
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is True
    assert data["version"] == 3
    assert "deleted" in data["message"]

    # Verify Langfuse delete was called
    fake_client.api.prompts.delete.assert_called_once_with("test_prompt", version=3)
