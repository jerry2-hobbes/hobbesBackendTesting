"""Organization delete service behavior."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from organizations.services import OrganizationService


ORG_ID = "8db09beb-6c61-4b70-a6b9-6b96fb560b9b"
USER_ID = "6ec736a1-2f47-4b36-9bfc-44ff606cf27f"


def _build_delete_service() -> OrganizationService:
    service = OrganizationService.__new__(OrganizationService)
    service.user_repository = SimpleNamespace(get_by_id=AsyncMock(return_value=SimpleNamespace(id=USER_ID)))
    service.organization_repository = SimpleNamespace(
        get_by_id=AsyncMock(return_value=SimpleNamespace(id=ORG_ID)),
        delete_organization=AsyncMock(return_value=True),
    )
    service.organization_members_repository = SimpleNamespace(
        get_user_role_in_organization=AsyncMock(return_value="owner")
    )
    return service


@pytest.mark.asyncio
async def test_delete_organization_runs_storage_cleanup_before_db_delete():
    service = _build_delete_service()
    events: list[str] = []

    async def _cleanup(_org_id: str):
        events.append("cleanup")

    async def _delete(_org_id: str):
        events.append("delete")
        return True

    service._cleanup_organization_storage = AsyncMock(side_effect=_cleanup)
    service.organization_repository.delete_organization = AsyncMock(side_effect=_delete)

    result = await service.delete_organization(ORG_ID, USER_ID)

    assert result.deleted_id == ORG_ID
    assert events == ["cleanup", "delete"]


@pytest.mark.asyncio
async def test_cleanup_organization_storage_suppresses_storage_failures(caplog):
    service = OrganizationService.__new__(OrganizationService)
    storage = SimpleNamespace(
        delete_organization_files=AsyncMock(side_effect=RuntimeError("storage unavailable")),
    )
    service._get_storage_service = MagicMock(return_value=storage)
    service._collect_organization_storage_paths = AsyncMock(return_value=(["session_audio/org/call.mp3"], {}))

    await service._cleanup_organization_storage(ORG_ID)

    storage.delete_organization_files.assert_awaited_once()
    assert "Storage cleanup failed" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_organization_storage_passes_explicit_paths_to_storage():
    service = OrganizationService.__new__(OrganizationService)
    storage = SimpleNamespace(
        delete_organization_files=AsyncMock(return_value=2),
    )
    service._get_storage_service = MagicMock(return_value=storage)
    service._collect_organization_storage_paths = AsyncMock(
        return_value=(
            ["knowledge_assets/org/file.pdf"],
            {"hobbes-demo-storage": ["video_clips/org/clip.mp4"]},
        )
    )

    await service._cleanup_organization_storage(ORG_ID)

    storage.delete_organization_files.assert_awaited_once_with(
        ORG_ID,
        explicit_paths=["knowledge_assets/org/file.pdf"],
        explicit_paths_by_bucket={"hobbes-demo-storage": ["video_clips/org/clip.mp4"]},
    )
