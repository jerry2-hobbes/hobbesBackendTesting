from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from daytona_demo import router as daytona_router


@dataclass
class _FakeSession:
    commits: int = 0
    rollbacks: int = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


@dataclass
class _FakeDraft:
    id: str
    organization_id: str
    recipe_key: str
    customer_key: str
    display_name: str
    status: str = "draft"
    latest_version_number: int = 0
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "organization_id": self.organization_id,
            "created_by_user_id": None,
            "updated_by_user_id": None,
            "recipe_key": self.recipe_key,
            "customer_key": self.customer_key,
            "display_name": self.display_name,
            "status": self.status,
            "latest_version_number": self.latest_version_number,
            "metadata": self.metadata,
            "created_at": None,
            "updated_at": None,
        }


@dataclass
class _FakeVersion:
    id: str
    recipe_record_id: str
    organization_id: str
    version_number: int
    recipe: dict
    metadata: dict = field(default_factory=dict)
    source: str | None = None
    change_summary: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "recipe_record_id": self.recipe_record_id,
            "organization_id": self.organization_id,
            "created_by_user_id": None,
            "version_number": self.version_number,
            "recipe": self.recipe,
            "metadata": self.metadata,
            "source": self.source,
            "change_summary": self.change_summary,
            "created_at": None,
        }


class _FakeCustomerRecipeService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.draft = _FakeDraft(
            id="draft-123",
            organization_id="org-123",
            recipe_key="acme",
            customer_key="acme",
            display_name="ACME Demo",
            metadata={"owner": "solutions"},
        )
        self.version = _FakeVersion(
            id="version-1",
            recipe_record_id="draft-123",
            organization_id="org-123",
            version_number=1,
            recipe={"id": "acme", "repositories": []},
            metadata={"analysis_id": "idx-1"},
            source="repo_index",
            change_summary="Initial draft",
        )

    async def save_draft(self, **kwargs):
        self.calls.append(("save_draft", kwargs))
        self.draft.status = kwargs["status"]
        self.draft.metadata = kwargs["metadata"]
        if kwargs["recipe"] is None:
            return SimpleNamespace(record=self.draft, version=None)
        return SimpleNamespace(record=self.draft, version=self.version)

    async def list_drafts(self, **kwargs):
        self.calls.append(("list_drafts", kwargs))
        return [self.draft]

    async def update_draft_metadata(self, **kwargs):
        self.calls.append(("update_draft_metadata", kwargs))
        if kwargs["recipe_record_id"] == "missing":
            return None
        self.draft.status = kwargs["status"] or self.draft.status
        self.draft.metadata = kwargs["metadata"] or self.draft.metadata
        self.draft.display_name = kwargs["display_name"] or self.draft.display_name
        return self.draft

    async def create_version(self, **kwargs):
        self.calls.append(("create_version", kwargs))
        if kwargs["recipe_record_id"] == "missing":
            return None
        self.version = _FakeVersion(
            id="version-2",
            recipe_record_id=kwargs["recipe_record_id"],
            organization_id=kwargs["organization_id"],
            version_number=2,
            recipe=kwargs["recipe"],
            metadata=kwargs["metadata"],
            source=kwargs["source"],
            change_summary=kwargs["change_summary"],
        )
        return self.version

    async def list_versions(self, **kwargs):
        self.calls.append(("list_versions", kwargs))
        return [self.version]


def _build_client(monkeypatch, service: _FakeCustomerRecipeService, session: _FakeSession) -> TestClient:
    async def fake_get_session():
        yield session

    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DAYTONA_DEMO_AUTH_BYPASS", "true")
    monkeypatch.setattr(daytona_router, "CustomerDemoRecipePersistenceService", lambda: service)

    app = FastAPI()
    app.dependency_overrides[daytona_router.get_session] = fake_get_session
    app.include_router(daytona_router.router)
    return TestClient(app)


@pytest.mark.unit
def test_customer_demo_recipe_draft_create_route_persists_optional_version(monkeypatch) -> None:
    service = _FakeCustomerRecipeService()
    session = _FakeSession()
    client = _build_client(monkeypatch, service, session)

    response = client.post(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts",
        json={
            "organization_id": "org-123",
            "recipe_key": "acme",
            "customer_key": "acme",
            "display_name": "ACME Demo",
            "status": "draft",
            "metadata": {"owner": "solutions"},
            "recipe": {"id": "acme", "repositories": []},
            "version_metadata": {"analysis_id": "idx-1"},
            "source": "repo_index",
            "change_summary": "Initial draft",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["draft"]["id"] == "draft-123"
    assert payload["draft"]["metadata"] == {"owner": "solutions"}
    assert payload["version"]["version_number"] == 1
    assert payload["version"]["source"] == "repo_index"
    assert session.commits == 1
    assert service.calls[0][0] == "save_draft"
    assert service.calls[0][1]["recipe"] == {"id": "acme", "repositories": []}
    assert service.calls[0][1]["session"] is session


@pytest.mark.unit
def test_customer_demo_recipe_draft_list_and_update_routes(monkeypatch) -> None:
    service = _FakeCustomerRecipeService()
    session = _FakeSession()
    client = _build_client(monkeypatch, service, session)

    list_response = client.get(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts",
        params={"organization_id": "org-123"},
    )
    assert list_response.status_code == 200
    assert list_response.json()[0]["recipe_key"] == "acme"

    update_response = client.patch(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts/draft-123",
        json={
            "organization_id": "org-123",
            "display_name": "ACME Reviewed Demo",
            "status": "pending_review",
            "metadata": {"reviewer": "solutions"},
        },
    )
    assert update_response.status_code == 200
    assert update_response.json()["display_name"] == "ACME Reviewed Demo"
    assert update_response.json()["status"] == "pending_review"
    assert update_response.json()["metadata"] == {"reviewer": "solutions"}
    assert session.commits == 1


@pytest.mark.unit
def test_customer_demo_recipe_version_create_and_list_routes(monkeypatch) -> None:
    service = _FakeCustomerRecipeService()
    session = _FakeSession()
    client = _build_client(monkeypatch, service, session)

    create_response = client.post(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts/draft-123/versions",
        json={
            "organization_id": "org-123",
            "recipe": {"id": "acme", "version": "2"},
            "metadata": {"analysis_id": "idx-2"},
            "source": "manual_edit",
            "change_summary": "Updated route metadata",
        },
    )
    assert create_response.status_code == 201
    assert create_response.json()["version_number"] == 2
    assert create_response.json()["recipe"] == {"id": "acme", "version": "2"}
    assert session.commits == 1

    list_response = client.get(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts/draft-123/versions",
        params={"organization_id": "org-123"},
    )
    assert list_response.status_code == 200
    assert list_response.json()[0]["source"] == "manual_edit"


@pytest.mark.unit
def test_customer_demo_recipe_routes_return_404_for_missing_draft(monkeypatch) -> None:
    service = _FakeCustomerRecipeService()
    session = _FakeSession()
    client = _build_client(monkeypatch, service, session)

    update_response = client.patch(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts/missing",
        json={"organization_id": "org-123", "status": "approved"},
    )
    assert update_response.status_code == 404

    version_response = client.post(
        "/api/daytona/sandboxes/customer-demo/recipes/drafts/missing/versions",
        json={"organization_id": "org-123", "recipe": {"id": "acme"}},
    )
    assert version_response.status_code == 404
