from __future__ import annotations

import pytest

from integrations import cartesia_pronunciation
from integrations.cartesia_pronunciation import CartesiaPronunciationError

pytestmark = pytest.mark.unit


def test_cartesia_pronunciation_version_is_read_from_env_at_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_pronunciation.os,
        "getenv",
        lambda key, default=None: "2099-01-01" if key == "CARTESIA_VERSION" else default,
    )

    assert cartesia_pronunciation._get_cartesia_version() == "2099-01-01"


def test_cartesia_pronunciation_base_url_is_read_from_env_at_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_pronunciation.os,
        "getenv",
        lambda key, default=None: "https://example.test" if key == "CARTESIA_BASE_URL" else default,
    )

    assert cartesia_pronunciation._get_cartesia_base_url() == "https://example.test"


def test_cartesia_pronunciation_default_version_matches_router_contract(monkeypatch) -> None:
    monkeypatch.delenv("CARTESIA_VERSION", raising=False)
    assert cartesia_pronunciation._get_cartesia_version() == "2026-03-01"


def test_cartesia_pronunciation_base_url_strips_trailing_slash(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_pronunciation.os,
        "getenv",
        lambda key, default=None: "https://example.test/" if key == "CARTESIA_BASE_URL" else default,
    )

    assert cartesia_pronunciation._get_cartesia_base_url() == "https://example.test"


@pytest.mark.asyncio
async def test_create_pronunciation_dict_uses_documented_collection_path(monkeypatch) -> None:
    captured = {}

    async def _fake_request(method: str, path: str, *, json_payload=None):
        captured.update(method=method, path=path, json_payload=json_payload)
        return {"id": "dict-123"}

    monkeypatch.setattr(cartesia_pronunciation, "_request_cartesia", _fake_request)

    dict_id = await cartesia_pronunciation.create_pronunciation_dict(
        name="Team Pronunciations",
        entries=[{"text": "Hobbes", "alias": "hobz"}],
    )

    assert dict_id == "dict-123"
    assert captured == {
        "method": "POST",
        "path": "/pronunciation-dicts/",
        "json_payload": {
            "name": "Team Pronunciations",
            "items": [{"text": "Hobbes", "alias": "hobz"}],
        },
    }


@pytest.mark.asyncio
async def test_update_pronunciation_dict_uses_id_path(monkeypatch) -> None:
    captured = {}

    async def _fake_request(method: str, path: str, *, json_payload=None):
        captured.update(method=method, path=path, json_payload=json_payload)
        return {"id": "dict-123"}

    monkeypatch.setattr(cartesia_pronunciation, "_request_cartesia", _fake_request)

    dict_id = await cartesia_pronunciation.update_pronunciation_dict(
        dict_id="dict-123",
        name="Team Pronunciations",
        entries=[{"text": "Hobbes", "alias": "hobz"}],
    )

    assert dict_id == "dict-123"
    assert captured == {
        "method": "PATCH",
        "path": "/pronunciation-dicts/dict-123",
        "json_payload": {
            "name": "Team Pronunciations",
            "items": [{"text": "Hobbes", "alias": "hobz"}],
        },
    }


@pytest.mark.asyncio
async def test_request_cartesia_follows_redirects_and_includes_error_body(monkeypatch) -> None:
    client_kwargs = {}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            client_kwargs.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def request(self, *_args, **_kwargs):
            return cartesia_pronunciation.httpx.Response(
                422,
                text='{"message":"Invalid pronunciation alias"}',
            )

    monkeypatch.setenv("CARTESIA_API_KEY", "test-key")
    monkeypatch.setattr(cartesia_pronunciation.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(CartesiaPronunciationError, match="Invalid pronunciation alias"):
        await cartesia_pronunciation._request_cartesia(
            "POST",
            "/pronunciation-dicts/",
            json_payload={"name": "Team Pronunciations", "items": []},
        )

    assert client_kwargs["follow_redirects"] is True
