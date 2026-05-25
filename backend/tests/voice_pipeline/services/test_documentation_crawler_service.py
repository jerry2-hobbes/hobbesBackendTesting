from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from db.repositories.documentation_page_repository import DocumentationPageRepository
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository,
)
from voice_pipeline.services.documentation.crawler_service import (
    DocumentationCrawlerService,
    PageDiscoveryResult,
)


pytestmark = pytest.mark.unit


class _FakeContentResult:
    def __init__(self, url: str, title: str, text: str, summary: str):
        self.url = url
        self.title = title
        self.text = text
        self.summary = summary


class _FakeExaResponse:
    def __init__(self, results):
        self.results = results


class _FakeExa:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get_contents(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


@pytest.mark.asyncio
async def test_fetch_contents_with_exa_uses_livecrawl_preferred():
    service = DocumentationCrawlerService.__new__(DocumentationCrawlerService)
    service.exa = _FakeExa(
        _FakeExaResponse(
            [
                _FakeContentResult(
                    url="https://docs.example.com/quickstart",
                    title="Quickstart",
                    text="Install and configure the product",
                    summary="Setup guide",
                )
            ]
        )
    )

    contents = await service._fetch_contents_with_exa(
        [{"url": "https://docs.example.com/quickstart", "path": "quickstart", "title": "Quickstart"}]
    )

    assert contents[0]["error"] is False
    assert service.exa.calls[0]["livecrawl"] == "preferred"


class _FakeSessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_delete_missing_paths_noops_on_empty_input():
    calls = {"execute": 0, "commit": 0}

    class _FakeSession:
        async def execute(self, stmt):
            calls["execute"] += 1
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            calls["commit"] += 1

    repo = DocumentationPageRepository(_FakeSession())
    deleted = await repo.delete_missing_paths_for_source(uuid.uuid4(), [])

    assert deleted == 0
    assert calls == {"execute": 0, "commit": 0}


@pytest.mark.asyncio
async def test_crawl_prunes_only_on_full_recrawl(monkeypatch):
    source_id = uuid.uuid4()
    source = SimpleNamespace(id=source_id, base_url="https://docs.example.com", crawl_status="completed")
    deleted_paths: list[list[str]] = []
    
    async def _get_source(self, _):
        return source

    async def _update_status(self, *args, **kwargs):
        return None

    async def _find_by_source_and_path(self, *args, **kwargs):
        return None

    async def _upsert_page(self, **kwargs):
        return None

    async def _delete_missing_paths(self, _, paths):
        deleted_paths.append(list(paths))
        return 1

    async def _discover_pages(base_url):
        return PageDiscoveryResult(
            pages=[{"url": "https://docs.example.com/intro", "path": "intro", "title": "Intro", "category": None}],
            strategy="sitemap",
        )

    async def _fetch_contents(page_infos):
        return [
            {"text": "Hello world", "summary": "Summary", "title": "Intro", "url": page_infos[0]["url"], "error": False}
        ]

    monkeypatch.setattr(
        "voice_pipeline.services.documentation.crawler_service.get_postgres_session",
        lambda: _FakeSessionContext(object()),
    )
    monkeypatch.setattr(
        OrganizationDocumentationSourceRepository,
        "__init__",
        lambda self, session: None,
    )
    monkeypatch.setattr(
        DocumentationPageRepository,
        "__init__",
        lambda self, session: None,
    )
    monkeypatch.setattr(
        OrganizationDocumentationSourceRepository,
        "get_by_id",
        _get_source,
    )
    monkeypatch.setattr(
        OrganizationDocumentationSourceRepository,
        "update_crawl_status",
        _update_status,
    )
    monkeypatch.setattr(
        DocumentationPageRepository,
        "find_by_source_and_path",
        _find_by_source_and_path,
    )
    monkeypatch.setattr(
        DocumentationPageRepository,
        "upsert_page",
        _upsert_page,
    )
    monkeypatch.setattr(
        DocumentationPageRepository,
        "delete_missing_paths_for_source",
        _delete_missing_paths,
    )

    service = DocumentationCrawlerService.__new__(DocumentationCrawlerService)
    service.exa_api_key = "test"
    service.exa = object()
    service._discover_pages = _discover_pages
    service._fetch_contents_with_exa = _fetch_contents
    service._calculate_checksum = lambda content: "checksum"

    result = await service.crawl_documentation_source(source_id, force_full_recrawl=False)
    assert result.success is True
    assert deleted_paths == []

    await service.crawl_documentation_source(source_id, force_full_recrawl=True)
    assert deleted_paths == [["intro"]]


@pytest.mark.asyncio
async def test_crawl_skips_pruning_when_discovery_degrades_to_base_url_fallback(monkeypatch):
    source_id = uuid.uuid4()
    source = SimpleNamespace(id=source_id, base_url="https://docs.example.com/intro", crawl_status="completed")
    deleted_paths: list[list[str]] = []

    async def _get_source(self, _):
        return source

    async def _update_status(self, *args, **kwargs):
        return None

    async def _find_by_source_and_path(self, *args, **kwargs):
        return None

    async def _upsert_page(self, **kwargs):
        return None

    async def _delete_missing_paths(self, _, paths):
        deleted_paths.append(list(paths))
        return 1

    async def _discover_pages(base_url):
        return PageDiscoveryResult(
            pages=[{"url": base_url, "path": "intro", "title": "Intro", "category": None}],
            strategy="base_url_fallback",
            used_base_url_fallback=True,
        )

    async def _fetch_contents(page_infos):
        return [
            {"text": "Hello world", "summary": "Summary", "title": "Intro", "url": page_infos[0]["url"], "error": False}
        ]

    monkeypatch.setattr(
        "voice_pipeline.services.documentation.crawler_service.get_postgres_session",
        lambda: _FakeSessionContext(object()),
    )
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "__init__", lambda self, session: None)
    monkeypatch.setattr(DocumentationPageRepository, "__init__", lambda self, session: None)
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "get_by_id", _get_source)
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "update_crawl_status", _update_status)
    monkeypatch.setattr(DocumentationPageRepository, "find_by_source_and_path", _find_by_source_and_path)
    monkeypatch.setattr(DocumentationPageRepository, "upsert_page", _upsert_page)
    monkeypatch.setattr(
        DocumentationPageRepository,
        "delete_missing_paths_for_source",
        _delete_missing_paths,
    )

    service = DocumentationCrawlerService.__new__(DocumentationCrawlerService)
    service.exa_api_key = "test"
    service.exa = object()
    service._discover_pages = _discover_pages
    service._fetch_contents_with_exa = _fetch_contents
    service._calculate_checksum = lambda content: "checksum"

    result = await service.crawl_documentation_source(source_id, force_full_recrawl=True)

    assert result.success is True
    assert deleted_paths == []


@pytest.mark.asyncio
async def test_crawl_persists_partial_failure_error_message(monkeypatch):
    source_id = uuid.uuid4()
    source = SimpleNamespace(id=source_id, base_url="https://docs.example.com", crawl_status="completed")
    status_updates: list[tuple[tuple, dict]] = []

    async def _get_source(self, _):
        return source

    async def _update_status(self, *args, **kwargs):
        status_updates.append((args, kwargs))
        return None

    async def _find_by_source_and_path(self, *args, **kwargs):
        return None

    async def _upsert_page(self, **kwargs):
        return None

    async def _discover_pages(base_url):
        return PageDiscoveryResult(
            pages=[{"url": "https://docs.example.com/intro", "path": "intro", "title": "Intro", "category": None}],
            strategy="sitemap",
        )

    async def _fetch_contents(page_infos):
        return [
            {"text": "", "summary": "", "title": "Intro", "url": page_infos[0]["url"], "error": True}
        ]

    monkeypatch.setattr(
        "voice_pipeline.services.documentation.crawler_service.get_postgres_session",
        lambda: _FakeSessionContext(object()),
    )
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "__init__", lambda self, session: None)
    monkeypatch.setattr(DocumentationPageRepository, "__init__", lambda self, session: None)
    monkeypatch.setattr(OrganizationDocumentationSourceRepository, "get_by_id", _get_source)
    monkeypatch.setattr(
        OrganizationDocumentationSourceRepository,
        "update_crawl_status",
        _update_status,
    )
    monkeypatch.setattr(DocumentationPageRepository, "find_by_source_and_path", _find_by_source_and_path)
    monkeypatch.setattr(DocumentationPageRepository, "upsert_page", _upsert_page)

    service = DocumentationCrawlerService.__new__(DocumentationCrawlerService)
    service.exa_api_key = "test"
    service.exa = object()
    service._discover_pages = _discover_pages
    service._fetch_contents_with_exa = _fetch_contents
    service._calculate_checksum = lambda content: "checksum"

    result = await service.crawl_documentation_source(source_id)

    assert result.success is True
    assert result.error_message == "1 pages failed during crawl"
    assert status_updates[-1][0][1] == "completed_with_errors"
    assert status_updates[-1][1]["error_message"] == "1 pages failed during crawl"


def test_filter_pages_by_prefix_walks_up_to_useful_docs_section():
    service = DocumentationCrawlerService.__new__(DocumentationCrawlerService)
    pages = [
        {
            "url": "https://docs.example.com/core/getting-started",
            "path": "core/getting-started",
            "title": "Getting Started",
            "category": "core",
        },
        {
            "url": "https://docs.example.com/core/api/auth",
            "path": "core/api/auth",
            "title": "Auth",
            "category": "core",
        },
    ]

    filtered = service._filter_pages_by_prefix(pages, "https://docs.example.com/core/introduction")

    assert [page["path"] for page in filtered] == ["getting-started", "api/auth"]
