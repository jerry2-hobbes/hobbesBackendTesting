from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from integrations import cartesia_router

pytestmark = pytest.mark.unit


def test_cartesia_version_is_read_from_env_at_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_router.os,
        "getenv",
        lambda key, default=None: "2099-01-01" if key == "CARTESIA_VERSION" else default,
    )

    assert cartesia_router._get_cartesia_version() == "2099-01-01"


def test_cartesia_voice_base_url_adds_https_when_protocol_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_router.os,
        "getenv",
        lambda key, default=None: "api.cartesia.ai" if key == "CARTESIA_BASE_URL" else default,
    )

    assert cartesia_router._get_cartesia_base_url_for_voices() == "https://api.cartesia.ai"


@pytest.mark.asyncio
async def test_fetch_all_cartesia_voices_breaks_on_duplicate_cursor(monkeypatch) -> None:
    calls: list[dict | None] = []

    async def _fake_fetch(_url: str, *, params=None):
        calls.append(params)
        return {
            "voices": [{"id": "voice-1", "name": "Voice One"}],
            "has_more": True,
        }

    monkeypatch.setattr(cartesia_router, "_fetch_cartesia_json", _fake_fetch)

    voices = await cartesia_router._fetch_all_cartesia_voices()

    assert len(calls) == 2
    assert len(voices) == 1
    assert voices[0]["id"] == "voice-1"


@pytest.mark.asyncio
async def test_resolve_pronunciation_context_rejects_invalid_org_id() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await cartesia_router._resolve_pronunciation_context_for_preview(
            session=SimpleNamespace(),
            current_user=SimpleNamespace(id="user-1"),
            organization_id="not-a-uuid",
        )

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_resolve_pronunciation_context_rejects_inaccessible_org(monkeypatch) -> None:
    class _FakeOrgMemberRepo:
        def __init__(self, _session) -> None:
            pass

        async def is_user_organization_member(self, **_kwargs) -> bool:
            return False

    monkeypatch.setattr(cartesia_router, "OrganizationMemberRepository", _FakeOrgMemberRepo)

    with pytest.raises(HTTPException) as exc_info:
        await cartesia_router._resolve_pronunciation_context_for_preview(
            session=SimpleNamespace(),
            current_user=SimpleNamespace(id="user-1"),
            organization_id="11111111-1111-1111-1111-111111111111",
        )

    assert exc_info.value.status_code == 403

@pytest.mark.asyncio
async def test_resolve_pronunciation_context_returns_dict_id_and_version(monkeypatch) -> None:
    class _FakeOrgMemberRepo:
        def __init__(self, _session) -> None:
            pass

        async def is_user_organization_member(self, **_kwargs) -> bool:
            return True

    class _FakePronunciationRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _organization_id):
            return SimpleNamespace(
                cartesia_dict_id=" dict-123 ",
                updated_at=datetime(2026, 3, 21, 10, 0, tzinfo=timezone.utc),
            )

    monkeypatch.setattr(cartesia_router, "OrganizationMemberRepository", _FakeOrgMemberRepo)
    monkeypatch.setattr(cartesia_router, "OrganizationPronunciationLibraryRepository", _FakePronunciationRepo)

    dict_id, pronunciation_version = await cartesia_router._resolve_pronunciation_context_for_preview(
        session=SimpleNamespace(),
        current_user=SimpleNamespace(id="user-1"),
        organization_id="11111111-1111-1111-1111-111111111111",
    )

    assert dict_id == "dict-123"
    assert pronunciation_version == "2026-03-21T10:00:00+00:00"


def test_preview_text_is_backend_controlled(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_router.os,
        "getenv",
        lambda key, default=None: "  Team-owned preview copy  " if key == "CARTESIA_PREVIEW_TEXT" else default,
    )

    assert cartesia_router._get_preview_tts_text() == "Team-owned preview copy"


def test_preview_cache_prefix_uses_nonempty_env_value(monkeypatch) -> None:
    monkeypatch.setattr(
        cartesia_router.os,
        "getenv",
        lambda key, default=None: "  voice_previews/custom  " if key == "CARTESIA_PREVIEW_CACHE_PREFIX" else default,
    )

    assert cartesia_router._get_preview_cache_prefix() == "voice_previews/custom"
