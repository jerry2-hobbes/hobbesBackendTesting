from __future__ import annotations

from typing import Any

import pytest

from daytona_demo import code_indexing_client as module
from daytona_demo.code_indexing_client import CodeIndexingClient


@pytest.mark.asyncio
async def test_create_repo_index_job_sends_api_key_header(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 202

        def json(self):
            return {"id": "job-123", "status": "queued"}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def request(self, method, url, *, headers=None, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr(module.httpx, "AsyncClient", FakeAsyncClient)

    client = CodeIndexingClient(
        base_url="https://code-indexing.example.com",
        api_key="test-api-key",
        timeout_seconds=3,
    )
    result = await client.create_repo_index_job(
        repo_url="https://github.com/acme/app.git",
        requested_by="user-123",
        trigger="repo_demo_recipe",
        target_ref="main",
        provider="github",
        default_branch="main",
        installation_id="installation-123",
        metadata={"recipe_id": "recipe-123"},
    )

    assert result == {"id": "job-123", "status": "queued"}
    assert captured["timeout"] == 3
    assert captured["method"] == "POST"
    assert captured["url"] == "https://code-indexing.example.com/repo-index-jobs"
    assert captured["headers"] == {"X-Hobbes-Code-Indexing-Key": "test-api-key"}
    assert captured["json"]["repo_url"] == "https://github.com/acme/app.git"
    assert captured["json"]["provider"] == "github"
    assert captured["json"]["default_branch"] == "main"
    assert captured["json"]["installation_id"] == "installation-123"
    assert captured["json"]["metadata"] == {"recipe_id": "recipe-123"}


@pytest.mark.asyncio
async def test_get_repo_index_job_sends_api_key_header(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"id": "job-123", "status": "complete"}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def request(self, method, url, *, headers=None, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = headers
            captured["kwargs"] = kwargs
            return FakeResponse()

    monkeypatch.setattr(module.httpx, "AsyncClient", FakeAsyncClient)

    client = CodeIndexingClient(
        base_url="https://code-indexing.example.com",
        api_key="test-api-key",
        timeout_seconds=3,
    )
    result = await client.get_repo_index_job("job-123")

    assert result == {"id": "job-123", "status": "complete"}
    assert captured["timeout"] == 3
    assert captured["method"] == "GET"
    assert captured["url"] == "https://code-indexing.example.com/repo-index-jobs/job-123"
    assert captured["headers"] == {"X-Hobbes-Code-Indexing-Key": "test-api-key"}
    assert captured["kwargs"] == {}


@pytest.mark.asyncio
async def test_create_recipe_candidate_sends_api_key_header(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"repo_index_id": "index-123", "candidate": {"status": "ok"}}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def request(self, method, url, *, headers=None, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = kwargs.get("json")
            return FakeResponse()

    monkeypatch.setattr(module.httpx, "AsyncClient", FakeAsyncClient)

    client = CodeIndexingClient(
        base_url="https://code-indexing.example.com",
        api_key="test-api-key",
        timeout_seconds=3,
    )
    result = await client.create_recipe_candidate(
        repo_index_id="index-123",
        metadata={"recipe_id": "recipe-123"},
    )

    assert result == {"repo_index_id": "index-123", "candidate": {"status": "ok"}}
    assert captured["timeout"] == 3
    assert captured["method"] == "POST"
    assert captured["url"] == "https://code-indexing.example.com/repo-indexes/index-123/recipe-candidate"
    assert captured["headers"] == {"X-Hobbes-Code-Indexing-Key": "test-api-key"}
    assert captured["json"] == {"metadata": {"recipe_id": "recipe-123"}}


@pytest.mark.asyncio
async def test_create_recipe_candidate_uses_longer_default_timeout(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"repo_index_id": "index-123", "candidate": {"status": "ok"}}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def request(self, method, url, *, headers=None, **kwargs):
            return FakeResponse()

    monkeypatch.setenv("CODE_INDEXING_API_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("CODE_INDEXING_API_RECIPE_CANDIDATE_TIMEOUT_SECONDS", "91")
    monkeypatch.setattr(module.httpx, "AsyncClient", FakeAsyncClient)

    client = CodeIndexingClient(base_url="https://code-indexing.example.com")
    await client.create_recipe_candidate(repo_index_id="index-123")

    assert captured["timeout"] == 91
