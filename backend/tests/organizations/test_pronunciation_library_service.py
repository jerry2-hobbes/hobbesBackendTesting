from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest

from integrations.cartesia_pronunciation import (
    CartesiaPronunciationError,
    CartesiaPronunciationNotFoundError,
)
from organizations.pronunciation_service import OrganizationPronunciationLibraryService
from organizations.schemas import PronunciationLibraryUpdateRequest

pytestmark = pytest.mark.unit


def _build_service() -> tuple[OrganizationPronunciationLibraryService, AsyncMock]:
    session = AsyncMock()
    service = OrganizationPronunciationLibraryService(session)
    service._verify_org_access = AsyncMock(return_value=True)  # type: ignore[assignment]
    return service, session


@pytest.mark.asyncio
async def test_update_library_fails_closed_when_cartesia_sync_fails(monkeypatch) -> None:
    service, session = _build_service()
    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()

    service.library_repo.get_by_organization_id = AsyncMock(return_value=None)  # type: ignore[method-assign]
    service.library_repo.upsert_for_organization = AsyncMock()  # type: ignore[method-assign]

    async def _raise_cartesia_error(*_args, **_kwargs):
        raise CartesiaPronunciationError("upstream down")

    monkeypatch.setattr(
        "organizations.pronunciation_service.create_pronunciation_dict",
        _raise_cartesia_error,
    )

    with pytest.raises(RuntimeError, match="upstream down"):
        await service.update_library(
            organization_id=organization_id,
            user_id=user_id,
            request=PronunciationLibraryUpdateRequest(
                entries=[{"text": "Hobbes", "alias": "hobz"}]
            ),
        )

    session.rollback.assert_awaited_once()
    service.library_repo.upsert_for_organization.assert_not_called()


@pytest.mark.asyncio
async def test_update_library_recreates_dictionary_when_upstream_missing(monkeypatch) -> None:
    service, session = _build_service()
    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    service.library_repo.get_by_organization_id = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(cartesia_dict_id="dict-old")
    )
    service.library_repo.upsert_for_organization = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            cartesia_dict_id="dict-new",
            entries=[{"text": "Hobbes", "alias": "hobz"}],
            updated_at=now,
        )
    )

    async def _missing_dict(*_args, **_kwargs):
        raise CartesiaPronunciationNotFoundError("not found")

    async def _create_dict(*_args, **_kwargs):
        return "dict-new"

    monkeypatch.setattr(
        "organizations.pronunciation_service.update_pronunciation_dict",
        _missing_dict,
    )
    monkeypatch.setattr(
        "organizations.pronunciation_service.create_pronunciation_dict",
        _create_dict,
    )

    response = await service.update_library(
        organization_id=organization_id,
        user_id=user_id,
        request=PronunciationLibraryUpdateRequest(
            entries=[{"text": "Hobbes", "alias": "hobz"}]
        ),
    )

    assert response.cartesia_dict_id == "dict-new"
    assert len(response.entries) == 1
    assert response.entries[0].text == "Hobbes"
    assert response.entries[0].alias == "hobz"
    service.library_repo.upsert_for_organization.assert_awaited_once()
    upsert_kwargs = service.library_repo.upsert_for_organization.await_args.kwargs
    assert upsert_kwargs["cartesia_dict_id"] == "dict-new"
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_library_with_empty_entries_without_existing_dict_skips_cartesia(monkeypatch) -> None:
    service, session = _build_service()
    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    service.library_repo.get_by_organization_id = AsyncMock(return_value=None)  # type: ignore[method-assign]
    service.library_repo.upsert_for_organization = AsyncMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(
            cartesia_dict_id=None,
            entries=[],
            updated_at=now,
        )
    )

    create_dict_mock = AsyncMock(return_value="unused")
    monkeypatch.setattr(
        "organizations.pronunciation_service.create_pronunciation_dict",
        create_dict_mock,
    )

    response = await service.update_library(
        organization_id=organization_id,
        user_id=user_id,
        request=PronunciationLibraryUpdateRequest(entries=[]),
    )

    assert response.cartesia_dict_id is None
    create_dict_mock.assert_not_awaited()
    service.library_repo.upsert_for_organization.assert_awaited_once()
    session.commit.assert_awaited_once()
