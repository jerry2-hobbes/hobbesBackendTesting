from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from knowledge.documentation_source_sync_service import crawl_and_sync_documentation_source
from voice_pipeline.services.documentation.crawler_service import CrawlResult


pytestmark = pytest.mark.unit


class _FakeSessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_failed_recrawl_only_marks_targeted_asset_failed(monkeypatch):
    source_id = uuid.uuid4()
    targeted_asset_id = uuid.uuid4()
    untouched_asset_id = uuid.uuid4()
    updated_ids: list[uuid.UUID] = []

    targeted_asset = SimpleNamespace(
        id=targeted_asset_id,
        processing_status="completed",
    )
    untouched_asset = SimpleNamespace(
        id=untouched_asset_id,
        processing_status="completed",
    )

    class _FakeCrawler:
        async def crawl_documentation_source(self, documentation_source_id, force_full_recrawl=False):
            return CrawlResult(
                success=False,
                total_pages=0,
                total_pages_discovered=0,
                pages_created=0,
                pages_updated=0,
                pages_failed=0,
                error_message="network timeout",
            )

    async def _get_assets(self, documentation_source_id):
        return [targeted_asset, untouched_asset]

    async def _update_asset(self, asset_id, **kwargs):
        updated_ids.append(asset_id)
        return None

    monkeypatch.setattr(
        "knowledge.documentation_source_sync_service.get_documentation_crawler_service",
        lambda: _FakeCrawler(),
    )
    monkeypatch.setattr(
        "knowledge.documentation_source_sync_service.get_postgres_session",
        lambda: _FakeSessionContext(SimpleNamespace(commit=_async_noop)),
    )
    monkeypatch.setattr(KnowledgeAssetRepository, "__init__", lambda self, session: setattr(self, "_session", session))
    monkeypatch.setattr(KnowledgeAssetRepository, "get_by_documentation_source_id", _get_assets)
    monkeypatch.setattr(KnowledgeAssetRepository, "update_asset", _update_asset)

    await crawl_and_sync_documentation_source(
        source_id,
        target_asset_ids=[targeted_asset_id],
    )

    assert updated_ids == [targeted_asset_id]


async def _async_noop(*args, **kwargs):
    return None
