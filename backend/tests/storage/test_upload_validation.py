"""Tests for storage upload image validation and path generation."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth.dependencies import get_current_user
from auth.schemas import UserResponse
from storage.router import router, _IMAGE_FILE_TYPES, _ALLOWED_IMAGE_CONTENT_TYPES, _IMAGE_MAX_SIZE
from storage.service import StorageService


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

ORG_ID = "org-test-123"
AGENT_KEY = "agent-abc"

_NOW = datetime.now(timezone.utc)


def _fake_user() -> UserResponse:
    return UserResponse(
        id=uuid.uuid4(),
        email="test@example.com",
        created_at=_NOW,
        updated_at=_NOW,
        organizations=[{"organization_id": ORG_ID, "role": "admin"}],
    )


def _build_app() -> FastAPI:
    """Create a minimal FastAPI app with the storage router and auth overridden."""
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: _fake_user()
    return app


# ---------------------------------------------------------------------------
# Router – content-type validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_rejects_non_image_content_type():
    """Uploading a PDF as an image file_type should return 400."""
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/api/storage/upload",
            data={"organizationId": ORG_ID, "fileType": "agent_logo", "agentKey": AGENT_KEY},
            files={"file": ("logo.pdf", b"fake-pdf-bytes", "application/pdf")},
        )
    assert resp.status_code == 400
    assert "Unsupported image format" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_upload_rejects_missing_content_type():
    """File with no content-type header should be rejected for image file types."""
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # httpx sends None content_type when we pass an empty string
        resp = await ac.post(
            "/api/storage/upload",
            data={"organizationId": ORG_ID, "fileType": "background_screenshot", "agentKey": AGENT_KEY},
            files={"file": ("img.bin", b"some-bytes", "application/octet-stream")},
        )
    assert resp.status_code == 400
    assert "Unsupported image format" in resp.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type", list(_ALLOWED_IMAGE_CONTENT_TYPES))
async def test_upload_accepts_valid_image_types(content_type: str):
    """All whitelisted image MIME types should pass validation."""
    app = _build_app()
    fake_response = {"url": "https://cdn.example.com/img.png", "storagePath": "agent_logos/x", "fileSize": 100, "contentType": content_type}

    mock_svc = MagicMock()
    mock_svc.upload_file = AsyncMock(return_value=fake_response)
    with patch("storage.router.storage_service", new=mock_svc):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            resp = await ac.post(
                "/api/storage/upload",
                data={"organizationId": ORG_ID, "fileType": "agent_logo", "agentKey": AGENT_KEY},
                files={"file": ("logo.png", b"\x89PNG\r\n", content_type)},
            )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_upload_rejects_oversized_image():
    """An image exceeding 5 MB should be rejected."""
    app = _build_app()
    # Create a payload slightly over 5 MB
    oversized = b"x" * (_IMAGE_MAX_SIZE + 1)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/api/storage/upload",
            data={"organizationId": ORG_ID, "fileType": "agent_logo", "agentKey": AGENT_KEY},
            files={"file": ("big.png", oversized, "image/png")},
        )
    assert resp.status_code == 400
    assert "File too large" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_upload_skips_validation_for_non_image_file_types():
    """Non-image file types (e.g. walkthrough_video) should not be subject to image validation."""
    app = _build_app()
    fake_response = {"url": "https://cdn.example.com/vid.mp4", "storagePath": "walkthroughs/x", "fileSize": 100, "contentType": "video/mp4"}

    mock_svc = MagicMock()
    mock_svc.upload_file = AsyncMock(return_value=fake_response)
    with patch("storage.router.storage_service", new=mock_svc):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            resp = await ac.post(
                "/api/storage/upload",
                data={"organizationId": ORG_ID, "fileType": "walkthrough_video"},
                files={"file": ("vid.mp4", b"fake-video", "video/mp4")},
            )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Router – org access
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_rejects_wrong_org():
    """User should not be able to upload to an org they don't belong to."""
    app = _build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/api/storage/upload",
            data={"organizationId": "wrong-org-999", "fileType": "agent_logo", "agentKey": AGENT_KEY},
            files={"file": ("logo.png", b"\x89PNG", "image/png")},
        )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Service – _generate_file_path for background_screenshot
# ---------------------------------------------------------------------------


def test_generate_file_path_background_screenshot_with_agent_key():
    """background_screenshot with agent_key should route to background_screenshots/."""
    svc = StorageService.__new__(StorageService)
    path = svc._generate_file_path("background_screenshot", ORG_ID, "hero.png", agent_key=AGENT_KEY)
    assert path.startswith(f"background_screenshots/{ORG_ID}/")
    assert AGENT_KEY in path
    assert path.endswith("_hero.png")


def test_generate_file_path_background_screenshot_without_agent_key():
    """background_screenshot without agent_key should fall through to misc/."""
    svc = StorageService.__new__(StorageService)
    path = svc._generate_file_path("background_screenshot", ORG_ID, "hero.png", agent_key=None)
    assert path.startswith(f"misc/{ORG_ID}/")


def test_generate_file_path_agent_logo():
    """agent_logo should route to agent_logos/."""
    svc = StorageService.__new__(StorageService)
    path = svc._generate_file_path("agent_logo", ORG_ID, "logo.png", agent_key=AGENT_KEY)
    assert path.startswith(f"agent_logos/{ORG_ID}/")


def test_sanitize_file_name_strips_emoji_and_spaces_for_storage_paths():
    svc = StorageService.__new__(StorageService)
    path = svc._generate_file_path(
        "knowledge_asset_text",
        ORG_ID,
        "Lucy Cave and Whitney Jones 🎉 Thanks to fo Transcript.txt",
    )
    assert path.startswith(f"knowledge_assets/{ORG_ID}/documents/")
    assert "🎉" not in path
    assert " " not in path
    assert path.endswith("_Lucy-Cave-and-Whitney-Jones-Thanks-to-fo-Transcript.txt")


def test_sanitize_file_name_falls_back_when_name_is_only_unicode_symbols():
    svc = StorageService.__new__(StorageService)
    path = svc._generate_file_path("knowledge_asset_text", ORG_ID, "🎉🔥.txt")
    assert path.endswith("_file.txt")


# ---------------------------------------------------------------------------
# Constants sanity checks
# ---------------------------------------------------------------------------


def test_image_file_types_set_is_not_empty():
    assert len(_IMAGE_FILE_TYPES) >= 5


def test_allowed_content_types_cover_common_formats():
    for expected in ("image/png", "image/jpeg", "image/webp"):
        assert expected in _ALLOWED_IMAGE_CONTENT_TYPES


def test_image_max_size_is_5mb():
    assert _IMAGE_MAX_SIZE == 5 * 1024 * 1024


# ---------------------------------------------------------------------------
# Service – organization cleanup helpers
# ---------------------------------------------------------------------------


class _FakeStorageBucket:
    def __init__(self, listings: dict[str, list[dict]]):
        self.listings = listings
        self.removed: list[list[str]] = []

    def list(self, path: str, options: dict):
        return self.listings.get(path, [])

    def remove(self, paths: list[str]):
        self.removed.append(paths)
        return []


class _FakeStorageRoot:
    def __init__(self, buckets: dict[str, _FakeStorageBucket]):
        self.buckets = buckets

    def from_(self, bucket_name: str):
        return self.buckets[bucket_name]


def _storage_service_with_fake_bucket(bucket: _FakeStorageBucket) -> StorageService:
    svc = StorageService.__new__(StorageService)
    svc.bucket_name = "hobbes-storage"
    svc.public_asset_base_url = ""
    svc.supabase = SimpleNamespace(storage=SimpleNamespace(from_=lambda _bucket: bucket))
    return svc


def _storage_service_with_fake_buckets(buckets: dict[str, _FakeStorageBucket]) -> StorageService:
    svc = StorageService.__new__(StorageService)
    svc.bucket_name = "hobbes-storage"
    svc.public_asset_base_url = ""
    svc.supabase = SimpleNamespace(storage=_FakeStorageRoot(buckets))
    return svc


def test_try_extract_path_from_supabase_storage_url():
    svc = StorageService.__new__(StorageService)
    svc.bucket_name = "hobbes-storage"
    svc.public_asset_base_url = ""

    assert (
        svc.try_extract_path_from_url(
            "https://example.supabase.co/storage/v1/object/public/hobbes-storage/session_audio/org/call.mp3?download=1"
        )
        == "session_audio/org/call.mp3"
    )
    assert svc.try_extract_path_from_url("https://example.com/not-storage.png") is None


@pytest.mark.asyncio
async def test_delete_files_dedupes_and_chunks_paths():
    bucket = _FakeStorageBucket({})
    svc = _storage_service_with_fake_bucket(bucket)

    deleted_count = await svc.delete_files(["a", "b", "a", "", "c"], chunk_size=2)

    assert deleted_count == 3
    assert bucket.removed == [["a", "b"], ["c"]]


@pytest.mark.asyncio
async def test_delete_organization_files_lists_prefixes_recursively_and_dedupes_explicit_paths():
    bucket = _FakeStorageBucket(
        {
            f"agent_logos/{ORG_ID}": [
                {"name": "logo.png", "id": "file-1", "metadata": {"size": 1}},
                {"name": "nested", "id": None, "metadata": None},
            ],
            f"agent_logos/{ORG_ID}/nested": [
                {"name": "icon.png", "id": "file-2", "metadata": {"size": 1}},
            ],
        }
    )
    svc = _storage_service_with_fake_bucket(bucket)

    deleted_count = await svc.delete_organization_files(
        ORG_ID,
        explicit_paths=["custom/video.mp4", "custom/video.mp4"],
    )

    assert deleted_count == 3
    assert bucket.removed == [[
        "custom/video.mp4",
        f"agent_logos/{ORG_ID}/logo.png",
        f"agent_logos/{ORG_ID}/nested/icon.png",
    ]]


@pytest.mark.asyncio
async def test_delete_organization_files_uses_explicit_bucket_for_bucketed_paths():
    default_bucket = _FakeStorageBucket({})
    demo_bucket = _FakeStorageBucket({})
    svc = _storage_service_with_fake_buckets({
        "hobbes-storage": default_bucket,
        "hobbes-demo-storage": demo_bucket,
    })

    deleted_count = await svc.delete_organization_files(
        ORG_ID,
        explicit_paths_by_bucket={
            "hobbes-storage": ["default/path.mp4"],
            "hobbes-demo-storage": ["demo/path.mp4"],
        },
    )

    assert deleted_count == 2
    assert default_bucket.removed == [["default/path.mp4"]]
    assert demo_bucket.removed == [["demo/path.mp4"]]
