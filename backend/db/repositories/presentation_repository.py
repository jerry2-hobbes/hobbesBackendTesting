"""
Repository for managing presentation decks and slides.
"""

from typing import List, Optional
from uuid import UUID
from sqlalchemy import select, and_, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, with_loader_criteria

from db.models.presentation import PresentationDeck, PresentationSlide
from db.repositories.base_repository import BaseRepository


class PresentationRepository(BaseRepository[PresentationDeck]):
    """Repository for presentation deck and slide operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, PresentationDeck)

    # Deck operations

    async def get_active_decks_for_organization(
        self,
        organization_id: UUID,
        include_slides: bool = True,
        active_slides_only: bool = True,
    ) -> List[PresentationDeck]:
        """Get all active presentation decks for an organization.

        Returned in ``created_at`` ascending order (oldest first) so that the
        ordering is stable and independent of upload order within a request.
        When slides are included, inactive slides are omitted by default so
        prompt/runtime callers only see agent-facing slide assets.
        """
        query = select(PresentationDeck).where(
            and_(
                PresentationDeck.organization_id == organization_id,
                PresentationDeck.is_active == True
            )
        ).order_by(PresentationDeck.created_at.asc())

        if include_slides:
            query = query.options(selectinload(PresentationDeck.slides))
            if active_slides_only:
                query = query.options(
                    with_loader_criteria(
                        PresentationSlide,
                        PresentationSlide.is_active == True,
                        include_aliases=True,
                    )
                )

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_active_deck_for_organization(
        self,
        organization_id: UUID,
        include_slides: bool = True
    ) -> Optional[PresentationDeck]:
        """Get the first active presentation deck for an organization (shim).

        Multiple decks may be active simultaneously. This helper preserves the
        historical single-deck API for callers that have not yet migrated to
        :meth:`get_active_decks_for_organization`. It returns the oldest active
        deck by ``created_at``, or ``None`` when the organization has no active
        deck. It never raises on multiple active rows.
        """
        decks = await self.get_active_decks_for_organization(
            organization_id=organization_id,
            include_slides=include_slides,
        )
        return decks[0] if decks else None

    async def get_all_decks_for_organization(
        self,
        organization_id: UUID,
        include_slides: bool = False
    ) -> List[PresentationDeck]:
        """Get all presentation decks for an organization."""
        query = select(PresentationDeck).where(
            PresentationDeck.organization_id == organization_id
        ).order_by(PresentationDeck.created_at.asc())

        if include_slides:
            query = query.options(selectinload(PresentationDeck.slides))

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def create_deck(
        self,
        organization_id: UUID,
        filename: str,
        title: str,
        total_slides: int,
        storage_path: str,
        description: Optional[str] = None,
        is_active: bool = True
    ) -> PresentationDeck:
        """Create a new presentation deck.

        Multiple decks can be active simultaneously; no siblings are affected
        when ``is_active=True``.
        """
        deck = PresentationDeck(
            organization_id=organization_id,
            filename=filename,
            title=title,
            description=description,
            total_slides=total_slides,
            storage_path=storage_path,
            is_active=is_active
        )

        self.session.add(deck)
        await self.session.flush()
        await self.session.refresh(deck)
        return deck

    async def activate_deck(
        self,
        deck_id: UUID,
        organization_id: UUID
    ) -> Optional[PresentationDeck]:
        """Mark a single deck as active without affecting sibling decks.

        Returns the updated deck, or ``None`` when the deck does not exist or
        belongs to a different organization.
        """
        deck = await self.get_by_id(deck_id)
        if not deck or deck.organization_id != organization_id:
            return None

        if deck.is_active:
            return deck

        deck.is_active = True
        await self.session.flush()
        await self.session.refresh(deck)
        return deck

    async def deactivate_deck(
        self,
        deck_id: UUID,
        organization_id: UUID
    ) -> Optional[PresentationDeck]:
        """Mark a single deck as inactive without affecting sibling decks.

        Returns the updated deck, or ``None`` when the deck does not exist or
        belongs to a different organization.
        """
        deck = await self.get_by_id(deck_id)
        if not deck or deck.organization_id != organization_id:
            return None

        if not deck.is_active:
            return deck

        deck.is_active = False
        await self.session.flush()
        await self.session.refresh(deck)
        return deck

    async def delete_deck(self, deck_id: UUID) -> bool:
        """Delete a presentation deck (and all its slides via CASCADE)."""
        deck = await self.get_by_id(deck_id)
        if deck:
            await self.session.delete(deck)
            await self.session.flush()
            return True
        return False

    # Slide operations

    async def get_slides_for_deck(
        self,
        deck_id: UUID,
        order_by_slide_number: bool = True,
        active_only: bool = False,
    ) -> List[PresentationSlide]:
        """Get all slides for a presentation deck."""
        query = select(PresentationSlide).where(
            PresentationSlide.deck_id == deck_id
        )
        if active_only:
            query = query.where(PresentationSlide.is_active == True)

        if order_by_slide_number:
            query = query.order_by(PresentationSlide.slide_number.asc())

        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_slide_by_number(
        self,
        deck_id: UUID,
        slide_number: int
    ) -> Optional[PresentationSlide]:
        """Get a specific slide by its number in a deck."""
        stmt = select(PresentationSlide).where(
            and_(
                PresentationSlide.deck_id == deck_id,
                PresentationSlide.slide_number == slide_number
            )
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_slide(
        self,
        deck_id: UUID,
        slide_number: int,
        image_url: str,
        title: str,
        content_summary: str,
        visual_description: str,
        use_case: str,
        key_points: Optional[List[str]] = None,
        topics: Optional[List[str]] = None,
        is_active: bool = False,
    ) -> PresentationSlide:
        """Create a new presentation slide."""
        slide = PresentationSlide(
            deck_id=deck_id,
            slide_number=slide_number,
            image_url=image_url,
            title=title,
            content_summary=content_summary,
            key_points=key_points or [],
            visual_description=visual_description,
            topics=topics or [],
            use_case=use_case,
            is_active=is_active,
        )

        self.session.add(slide)
        await self.session.flush()
        await self.session.refresh(slide)
        return slide

    async def create_slides_bulk(
        self,
        slides_data: List[dict]
    ) -> List[PresentationSlide]:
        """Create multiple slides in bulk."""
        slides = []

        for slide_data in slides_data:
            slide = PresentationSlide(**slide_data)
            self.session.add(slide)
            slides.append(slide)

        await self.session.flush()

        # Refresh all slides to get their IDs
        for slide in slides:
            await self.session.refresh(slide)

        return slides

    async def update_slide(
        self,
        slide_id: UUID,
        **updates
    ) -> Optional[PresentationSlide]:
        """Update slide fields."""
        stmt = select(PresentationSlide).where(PresentationSlide.id == slide_id)
        result = await self.session.execute(stmt)
        slide = result.scalar_one_or_none()

        if slide:
            for key, value in updates.items():
                if hasattr(slide, key):
                    setattr(slide, key, value)

            await self.session.flush()
            await self.session.refresh(slide)

        return slide

    async def set_slide_active(
        self,
        slide_id: UUID,
        is_active: bool,
    ) -> Optional[PresentationSlide]:
        """Set a single slide's agent-facing availability."""
        return await self.update_slide(
            slide_id,
            is_active=is_active,
            catalog_status="active" if is_active else "library_only",
        )

    async def delete_slide(self, slide_id: UUID) -> bool:
        """Delete a presentation slide."""
        stmt = select(PresentationSlide).where(PresentationSlide.id == slide_id)
        result = await self.session.execute(stmt)
        slide = result.scalar_one_or_none()

        if slide:
            await self.session.delete(slide)
            await self.session.flush()
            return True

        return False

    async def count_slides_for_deck(self, deck_id: UUID) -> int:
        """Count slide rows for a deck."""
        result = await self.session.execute(
            select(func.count(PresentationSlide.id)).where(PresentationSlide.deck_id == deck_id)
        )
        return int(result.scalar_one() or 0)
