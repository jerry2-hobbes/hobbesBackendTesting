"""Tests for knowledge asset API authorization and routing."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository,
)
from knowledge.router import router, _user_has_org_access

pytestmark = pytest.mark.unit

_ORG_ID = uuid.uuid4()
_OTHER_ORG = uuid.uuid4()
_USER_ID = uuid.uuid4()
_ASSET_ID = uuid.uuid4()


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


def _build_app(user=None):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: user or _fake_user()
    app.dependency_overrides[get_session] = _FakeSession
    return app


def _patch_repo_init(monkeypatch):
    """Allow KnowledgeAssetRepository to accept our _FakeSession."""
    monkeypatch.setattr(
        KnowledgeAssetRepository,
        "__init__",
        lambda self, session: setattr(self, "_session", session),
    )
    monkeypatch.setattr(
        OrganizationDocumentationSourceRepository,
        "__init__",
        lambda self, session: setattr(self, "_session", session),
    )


# ---------------------------------------------------------------------------
# Tests — _user_has_org_access helper
# ---------------------------------------------------------------------------

def test_user_has_org_access_match():
    user = _fake_user(_ORG_ID)
    assert _user_has_org_access(user, _ORG_ID) is True


def test_user_has_org_access_no_match():
    user = _fake_user(_ORG_ID)
    assert _user_has_org_access(user, _OTHER_ORG) is False


# ---------------------------------------------------------------------------
# Tests — 403 Forbidden for wrong org
# ---------------------------------------------------------------------------

def test_create_file_asset_forbidden():
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        "/api/knowledge-assets",
        json={
            "organization_id": str(_OTHER_ORG),
            "storage_path": "ka/org/f.pdf",
            "filename": "f.pdf",
            "file_type": "pdf",
        },
    )

    assert resp.status_code == 403


@pytest.mark.parametrize("file_type,filename", [
    ("markdown", "notes.md"),
    ("text", "notes.txt"),
])
def test_upload_url_accepts_text_asset_types(file_type, filename):
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        "/api/knowledge-assets/upload-url",
        json={
            "organization_id": str(_OTHER_ORG),
            "filename": filename,
            "file_type": file_type,
        },
    )

    assert resp.status_code == 403


@pytest.mark.parametrize("file_type,filename", [
    ("markdown", "notes.md"),
    ("text", "notes.txt"),
])
def test_create_file_asset_accepts_text_asset_types(file_type, filename):
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        "/api/knowledge-assets",
        json={
            "organization_id": str(_OTHER_ORG),
            "storage_path": f"ka/org/{filename}",
            "filename": filename,
            "file_type": file_type,
        },
    )

    assert resp.status_code == 403


def test_create_url_asset_forbidden():
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        "/api/knowledge-assets/url",
        json={
            "organization_id": str(_OTHER_ORG),
            "url": "https://example.com",
        },
    )

    assert resp.status_code == 403


def test_list_assets_forbidden():
    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.get(
        "/api/knowledge-assets",
        params={"organization_id": str(_OTHER_ORG)},
    )

    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Tests — 404 Not Found
# ---------------------------------------------------------------------------

async def _always_none(self, *a, **kw):
    return None


def test_get_asset_not_found(monkeypatch):
    _patch_repo_init(monkeypatch)
    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _always_none)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.get(f"/api/knowledge-assets/{_ASSET_ID}")
    assert resp.status_code == 404


def test_delete_asset_not_found(monkeypatch):
    _patch_repo_init(monkeypatch)
    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _always_none)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.delete(f"/api/knowledge-assets/{_ASSET_ID}")
    assert resp.status_code == 404


def test_refresh_asset_not_found(monkeypatch):
    _patch_repo_init(monkeypatch)
    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _always_none)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(f"/api/knowledge-assets/{_ASSET_ID}/refresh")
    assert resp.status_code == 404


def test_refresh_documentation_asset_uses_docs_crawl_path(monkeypatch):
    _patch_repo_init(monkeypatch)

    asset = SimpleNamespace(
        id=_ASSET_ID,
        organization_id=_ORG_ID,
        documentation_source_id=uuid.uuid4(),
        asset_type="url",
        title="Docs",
        filename=None,
        url="https://docs.example.com",
        url_type="documentation",
        file_size_bytes=None,
        summary=None,
        processing_status="completed",
        processing_error=None,
        facets=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        processed_at=None,
    )
    source = SimpleNamespace(id=asset.documentation_source_id, crawl_status="completed")
    scheduled = {}

    async def _get_asset(self, asset_id):
        return asset

    async def _update_asset(self, asset_id, **kwargs):
        for key, value in kwargs.items():
            setattr(asset, key, value)
        return asset

    async def _get_source(self, source_id):
        return source

    async def _unexpected_refresh(self, asset_id):
        raise AssertionError("single-page refresh should not be used for documentation assets")

    async def _fake_docs_crawl(documentation_source_id, **kwargs):
        scheduled["source_id"] = documentation_source_id
        scheduled["kwargs"] = kwargs

    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _get_asset)
    monkeypatch.setattr(KnowledgeAssetRepository, "update_asset", _update_asset)
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "get_by_id", _get_source)
    monkeypatch.setattr("knowledge.router.crawl_and_sync_documentation_source", _fake_docs_crawl)
    monkeypatch.setattr("knowledge.service.KnowledgeAssetService.refresh_asset", _unexpected_refresh)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(f"/api/knowledge-assets/{_ASSET_ID}/refresh")

    assert resp.status_code == 200
    assert resp.json()["processing_status"] == "processing"
    assert str(scheduled["source_id"]) == str(asset.documentation_source_id)
    assert scheduled["kwargs"]["force_full_recrawl"] is False
    assert scheduled["kwargs"]["target_asset_ids"] == [asset.id]


def test_refresh_documentation_asset_accepts_full_recrawl_mode(monkeypatch):
    _patch_repo_init(monkeypatch)

    asset = SimpleNamespace(
        id=_ASSET_ID,
        organization_id=_ORG_ID,
        documentation_source_id=uuid.uuid4(),
        asset_type="url",
        title="Docs",
        filename=None,
        url="https://docs.example.com",
        url_type="documentation",
        file_size_bytes=None,
        summary=None,
        processing_status="completed",
        processing_error=None,
        facets=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        processed_at=None,
    )
    source = SimpleNamespace(id=asset.documentation_source_id, crawl_status="completed")
    scheduled = {}

    async def _get_asset(self, asset_id):
        return asset

    async def _update_asset(self, asset_id, **kwargs):
        for key, value in kwargs.items():
            setattr(asset, key, value)
        return asset

    async def _get_source(self, source_id):
        return source

    async def _fake_docs_crawl(documentation_source_id, **kwargs):
        scheduled["source_id"] = documentation_source_id
        scheduled["kwargs"] = kwargs

    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _get_asset)
    monkeypatch.setattr(KnowledgeAssetRepository, "update_asset", _update_asset)
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "get_by_id", _get_source)
    monkeypatch.setattr("knowledge.router.crawl_and_sync_documentation_source", _fake_docs_crawl)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        f"/api/knowledge-assets/{_ASSET_ID}/refresh",
        json={"mode": "full_recrawl"},
    )

    assert resp.status_code == 200
    assert scheduled["kwargs"]["force_full_recrawl"] is True


def test_refresh_full_recrawl_rejected_for_non_documentation_asset(monkeypatch):
    _patch_repo_init(monkeypatch)

    asset = SimpleNamespace(
        id=_ASSET_ID,
        organization_id=_ORG_ID,
        documentation_source_id=None,
        asset_type="url",
        title="Site",
        filename=None,
        url="https://example.com",
        url_type="landing_page",
        file_size_bytes=None,
        summary=None,
        processing_status="completed",
        processing_error=None,
        facets=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        processed_at=None,
    )

    async def _get_asset(self, asset_id):
        return asset

    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _get_asset)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.post(
        f"/api/knowledge-assets/{_ASSET_ID}/refresh",
        json={"mode": "full_recrawl"},
    )

    assert resp.status_code == 400


def test_get_documentation_asset_includes_page_count_and_inventory(monkeypatch):
    _patch_repo_init(monkeypatch)

    asset = SimpleNamespace(
        id=_ASSET_ID,
        organization_id=_ORG_ID,
        documentation_source_id=uuid.uuid4(),
        documentation_source=SimpleNamespace(
            total_pages_crawled=2,
            crawl_status="completed_with_errors",
            crawl_error_message="1 pages failed during crawl",
            last_crawled_at=datetime.now(timezone.utc),
        ),
        asset_type="url",
        title="Docs",
        filename=None,
        url="https://docs.example.com",
        url_type="documentation",
        file_size_bytes=None,
        summary="Docs summary",
        processing_status="completed",
        processing_error=None,
        facets=None,
        extracted_content={
            "coverage_stats": {
                "total_pages_succeeded": 2,
            },
            "page_inventory": [
                {
                    "path": "intro",
                    "title": "Introduction",
                    "category": "Core",
                    "page_type": "overview",
                    "word_count": 320,
                    "importance_score": 1.0,
                },
                {
                    "path": "api/auth",
                    "title": "Auth API",
                    "category": "API",
                    "page_type": "reference",
                    "word_count": 540,
                    "importance_score": 0.45,
                },
            ],
        },
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        processed_at=None,
    )

    async def _get_asset(self, asset_id):
        return asset

    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_id", _get_asset)

    app = _build_app(_fake_user(_ORG_ID))
    client = TestClient(app)

    resp = client.get(f"/api/knowledge-assets/{_ASSET_ID}")

    assert resp.status_code == 200
    assert resp.json()["documentation_page_count"] == 2
    assert resp.json()["documentation_crawl_status"] == "completed_with_errors"
    assert resp.json()["documentation_crawl_error_message"] == "1 pages failed during crawl"
    assert len(resp.json()["documentation_pages"]) == 2
