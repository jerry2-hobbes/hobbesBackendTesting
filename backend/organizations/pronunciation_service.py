"""
Service layer for organization pronunciation libraries.
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.organization_pronunciation_library_repository import (
    OrganizationPronunciationLibraryRepository,
)
from integrations.cartesia_pronunciation import (
    CartesiaPronunciationError,
    CartesiaPronunciationNotFoundError,
    create_pronunciation_dict,
    update_pronunciation_dict,
)
from organizations.schemas import (
    PronunciationLibraryResponse,
    PronunciationLibraryUpdateRequest,
)


class OrganizationPronunciationLibraryService:
    """Manage org-level pronunciation libraries and Cartesia synchronization."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.member_repo = OrganizationMemberRepository(session)
        self.library_repo = OrganizationPronunciationLibraryRepository(session)

    async def _verify_org_access(self, organization_id: UUID, user_id: UUID) -> bool:
        return await self.member_repo.is_user_organization_member(
            user_id=str(user_id),
            organization_id=str(organization_id),
        )

    @staticmethod
    def _build_cartesia_dict_name(organization_id: UUID) -> str:
        return f"Hobbes Org {str(organization_id)[:8]} Pronunciations"

    @staticmethod
    def _normalize_entries(request: PronunciationLibraryUpdateRequest) -> list[dict[str, str]]:
        return [
            {
                "text": entry.text.strip(),
                "alias": entry.alias.strip(),
            }
            for entry in request.entries
        ]

    @staticmethod
    def _to_response(
        *,
        organization_id: UUID,
        cartesia_dict_id: Optional[str],
        entries: list[dict[str, str]],
        updated_at,
    ) -> PronunciationLibraryResponse:
        return PronunciationLibraryResponse(
            organization_id=str(organization_id),
            cartesia_dict_id=cartesia_dict_id,
            entries=entries,
            updated_at=updated_at,
        )

    async def get_library(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
    ) -> PronunciationLibraryResponse:
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        record = await self.library_repo.get_by_organization_id(organization_id)
        if record is None:
            return self._to_response(
                organization_id=organization_id,
                cartesia_dict_id=None,
                entries=[],
                updated_at=None,
            )

        entries = record.entries if isinstance(record.entries, list) else []
        return self._to_response(
            organization_id=organization_id,
            cartesia_dict_id=record.cartesia_dict_id,
            entries=entries,
            updated_at=record.updated_at,
        )

    async def update_library(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
        request: PronunciationLibraryUpdateRequest,
    ) -> PronunciationLibraryResponse:
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        record = await self.library_repo.get_by_organization_id(organization_id)
        entries = self._normalize_entries(request)
        dict_name = self._build_cartesia_dict_name(organization_id)
        cartesia_dict_id = record.cartesia_dict_id if record else None

        if not entries and not cartesia_dict_id:
            updated_record = await self.library_repo.upsert_for_organization(
                organization_id=organization_id,
                entries=[],
                cartesia_dict_id=None,
                updated_by_user_id=user_id,
            )
            await self.session.commit()
            return self._to_response(
                organization_id=organization_id,
                cartesia_dict_id=updated_record.cartesia_dict_id,
                entries=updated_record.entries if isinstance(updated_record.entries, list) else [],
                updated_at=updated_record.updated_at,
            )

        try:
            if cartesia_dict_id:
                try:
                    cartesia_dict_id = await update_pronunciation_dict(
                        dict_id=cartesia_dict_id,
                        name=dict_name,
                        entries=entries,
                    )
                except CartesiaPronunciationNotFoundError:
                    # Upstream dictionary was deleted; recreate and persist fresh ID.
                    cartesia_dict_id = await create_pronunciation_dict(
                        name=dict_name,
                        entries=entries,
                    )
            else:
                cartesia_dict_id = await create_pronunciation_dict(
                    name=dict_name,
                    entries=entries,
                )
        except CartesiaPronunciationError as exc:
            await self.session.rollback()
            raise RuntimeError(str(exc)) from exc

        updated_record = await self.library_repo.upsert_for_organization(
            organization_id=organization_id,
            entries=entries,
            cartesia_dict_id=cartesia_dict_id,
            updated_by_user_id=user_id,
        )
        await self.session.commit()

        return self._to_response(
            organization_id=organization_id,
            cartesia_dict_id=updated_record.cartesia_dict_id,
            entries=updated_record.entries if isinstance(updated_record.entries, list) else [],
            updated_at=updated_record.updated_at,
        )
