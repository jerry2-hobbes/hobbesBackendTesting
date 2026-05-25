from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from knowledge.documentation_training_snapshot_service import (
    CrawlSnapshotStats,
    DocumentationTrainingSnapshotService,
)


pytestmark = pytest.mark.unit


class _FakePageRepo:
    def __init__(self, pages):
        self.pages = pages

    async def get_by_source_id(self, source_id):
        return self.pages


class _FakeAssetRepo:
    def __init__(self, assets):
        self.assets = assets
        self.updates = []

    async def get_by_documentation_source_id(self, source_id):
        return self.assets

    async def update_asset(self, asset_id, **kwargs):
        self.updates.append((asset_id, kwargs))
        return kwargs


class _FakeSourceRepo:
    def __init__(self, source):
        self.source = source

    async def get_by_id(self, source_id):
        return self.source


def _page(path: str, title: str, *, category: str | None = None, description: str = "", content: str = ""):
    return SimpleNamespace(
        id=uuid.uuid4(),
        path=path,
        title=title,
        category=category,
        description=description,
        content=content or f"{title} content",
        word_count=len((content or f"{title} content").split()),
    )


@pytest.mark.asyncio
async def test_snapshot_service_builds_topic_summaries_and_updates_linked_assets(monkeypatch):
    source = SimpleNamespace(id=uuid.uuid4(), source_name="Example Docs")
    assets = [SimpleNamespace(id=uuid.uuid4()), SimpleNamespace(id=uuid.uuid4())]
    pages = [
        _page("overview", "Overview", description="What the product does and who it helps."),
        _page("quickstart/install", "Quickstart Install", category="Guides", description="Install and configure the SDK."),
        _page("api/auth", "API Auth", category="API", description="Authentication and API key setup."),
    ]

    service = DocumentationTrainingSnapshotService.__new__(DocumentationTrainingSnapshotService)
    service.db_session = None
    service.page_repo = _FakePageRepo(pages)
    service.asset_repo = _FakeAssetRepo(assets)
    service.source_repo = _FakeSourceRepo(source)
    service._summary_client = None
    service._summary_model = "test-model"

    async def _fake_facets(source_name, page_inventory):
        return {"features": [{"name": "Auth"}], "integrations": ["Slack"]}

    monkeypatch.setattr(service, "_build_aggregated_facets", _fake_facets)

    result = await service.build_training_snapshot_from_documentation_source(
        source.id,
        crawl_stats=CrawlSnapshotStats(
            total_pages_discovered=4,
            total_pages_succeeded=3,
            total_pages_failed=1,
        ),
    )

    assert result["summary"]
    assert len(result["extracted_content"]["topic_summaries"]) >= 2
    assert result["extracted_content"]["coverage_stats"]["total_pages_failed"] == 1
    assert len(service.asset_repo.updates) == 2


def test_page_classifier_prefers_reference_and_getting_started():
    service = DocumentationTrainingSnapshotService.__new__(DocumentationTrainingSnapshotService)

    assert service._classify_page("API Reference", "api/reference") == "reference"
    assert service._classify_page("Quickstart", "guides/quickstart") == "getting_started"
    assert service._classify_page("Release Notes", "changelog/2026-04") == "changelog"
