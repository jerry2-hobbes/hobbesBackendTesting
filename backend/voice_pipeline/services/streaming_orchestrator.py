from __future__ import annotations

"""
High-level coordinator for browser call sessions.
"""
import asyncio
import datetime as dt
import logging
import uuid
from typing import Optional

from voice_pipeline import notifier
from voice_pipeline.config import PhoneConfig, phone_config
from voice_pipeline.core.models import (
    MAX_SLIDES_PER_DECK,
    PhoneCallSession,
    PhoneCallStartRequest,
    PhoneCallStartResponse,
    PhoneCallStatus,
    PresentationDeck as PydanticPresentationDeck,
    PresentationSlide as PydanticPresentationSlide,
    VisitorCompanyContext,
    truncate_deck_slides,
)
from voice_pipeline.repository import PhoneCallSessionRepository, PostgresCallSessionRepository

from db.postgres.postgres_session import get_postgres_session, get_postgres_read_session
from db.repositories.context_pack_repository import ContextPackRepository
from db.repositories.presentation_repository import PresentationRepository
from voice_pipeline.services.sales_agent_service import get_sales_agent_for_org

logger = logging.getLogger(__name__)


class StreamingOrchestrator:
    """
    Orchestrates the resources needed for a browser call session.

    Responsibilities:
    - Create and manage browser call sessions.
    - Load presentation metadata for agent context.
    - Coordinate teardown when the call ends.
    """

    def __init__(
        self,
        config: PhoneConfig = phone_config,
        call_session_repository: Optional[PhoneCallSessionRepository] = None,
    ) -> None:
        self._config = config
        self._call_sessions = call_session_repository or PostgresCallSessionRepository()

    async def start_call(self, request: PhoneCallStartRequest) -> PhoneCallStartResponse:
        """Prepare a new browser call session."""
        return await self._start_browser_call(request)

    async def _start_browser_call(self, request: PhoneCallStartRequest) -> PhoneCallStartResponse:
        """Set up a browser voice session."""
        call_id = uuid.uuid4()

        metadata = dict(request.metadata)
        organization_id = request.organization_id
        if organization_id:
            metadata.setdefault("organization_id", organization_id)
        if request.name:
            metadata.setdefault("name", request.name)
        if request.email:
            metadata.setdefault("email", request.email)
        if request.phone:
            metadata.setdefault("phone", request.phone)
        if request.business:
            metadata.setdefault("business", request.business)
        metadata.setdefault("channel", "browser")
        metadata.setdefault("call_session_status", PhoneCallStatus.IN_PROGRESS.value)
        metadata.setdefault("call_id", str(call_id))
        # Transport is a server-side rollout flag. Never trust client-provided
        # metadata for selecting the voice pipeline.
        metadata["phone_transport"] = "websocket"

        # Research fields (research_pending, research_domain) are set in
        # request.metadata by api.py before reaching here, so they're
        # already included via dict(request.metadata) above.

        # Load context pack if one was specified
        context_pack_context: Optional[str] = None
        if request.context_pack_id and organization_id:
            try:
                cp_uuid = uuid.UUID(request.context_pack_id)
                org_uuid = uuid.UUID(organization_id)
                async with get_postgres_read_session() as db:
                    repo = ContextPackRepository(db)
                    pack = await repo.get_by_id_and_org(cp_uuid, org_uuid)
                    if pack and pack.is_active:
                        context_pack_context = pack.context_text
                        metadata["context_pack_id"] = str(pack.id)
                        metadata["context_pack_name"] = pack.name
                        # Pre-fill user fields from context pack (widget values take priority)
                        if pack.prefill_name and not request.name:
                            request.name = pack.prefill_name
                            metadata["name"] = pack.prefill_name
                        if pack.prefill_email and not request.email:
                            request.email = pack.prefill_email
                            metadata["email"] = pack.prefill_email
                        if pack.prefill_phone and not request.phone:
                            request.phone = pack.prefill_phone
                            metadata["phone"] = pack.prefill_phone
                        if context_pack_context:
                            metadata["context_pack_context"] = context_pack_context
                        logger.info("Loaded context pack '%s' for call %s", pack.name, call_id)
                    else:
                        logger.warning("Context pack %s not found or inactive for org %s", request.context_pack_id, organization_id)
            except Exception as exc:
                logger.warning("Failed to load context pack %s: %s", request.context_pack_id, exc)

        session = PhoneCallSession(
            call_id=call_id,
            widget_user_id=request.widget_user_id,
            widget_session_id=request.widget_session_id,
            organization_id=organization_id,
            customer_id=request.customer_id,
            name=request.name,
            email=request.email,
            phone=request.phone,
            business=request.business,
            send_recap_email=request.send_recap_email,
            metadata=metadata,
        )
        session.status = PhoneCallStatus.IN_PROGRESS
        session.metadata["call_session_status"] = PhoneCallStatus.IN_PROGRESS.value
        session = await self._call_sessions.create_session(session)

        logger.info(
            "Created browser session %s (org=%s, widget_user=%s) metadata=%s",
            call_id,
            organization_id,
            request.widget_user_id,
            metadata,
        )

        # Load presentation + sales agent in parallel (both are read-only)
        await asyncio.gather(
            self._load_presentation_metadata(session),
            self._load_sales_agent_calendar_link(session),
        )

        # Persist any updates to the session (presentation, calendar)
        session = await self._call_sessions.update_session(session)

        await notifier.broadcast_status(str(call_id), session.status.value, session.metadata)

        expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)

        # Strip internal prompt text from the HTTP response (broadcast_status handles its own filtering)
        response_metadata = {
            k: v
            for k, v in session.metadata.items()
            if k != "context_pack_context"
        }

        return PhoneCallStartResponse(
            call_id=str(call_id),
            browser_stream_websocket_url=None,
            expires_at=expires_at,
            metadata=response_metadata,
        )

    async def end_call(self, call_id: uuid.UUID) -> None:
        """Clean up resources associated with the call."""
        logger.info("Ending browser call %s", call_id)
        session = await self._call_sessions.get_by_call_id(call_id)
        if session:
            session.mark_completed()
            await self._call_sessions.update_session(session)
            await notifier.broadcast_status(str(call_id), session.status.value, session.metadata)

    async def _load_presentation_metadata(self, session: PhoneCallSession) -> None:
        """Load presentation metadata (titles, summaries, topics, use_case) for agent context."""
        if not session.organization_id:
            logger.debug(
                "[PRESENTATION_META] No organization_id for session %s, skipping metadata load",
                session.call_id
            )
            return

        try:
            async with get_postgres_read_session() as db_session:
                presentation_repo = PresentationRepository(db_session)

                # Load every active deck; multiple decks can be active at once.
                decks = await presentation_repo.get_active_decks_for_organization(
                    organization_id=uuid.UUID(session.organization_id),
                    include_slides=True,
                )

                if not decks:
                    logger.info(
                        "[PRESENTATION_META] No active deck found for organization %s",
                        session.organization_id,
                    )
                    return

                decks = [deck for deck in decks if getattr(deck, "slides", None)]
                if not decks:
                    logger.info(
                        "[PRESENTATION_META] No active slides found for organization %s",
                        session.organization_id,
                    )
                    return

                # Singular ``presentation_deck`` is kept as a presence flag and
                # points at the first active deck (created_at ASC). Tool
                # handlers that gate on "any deck loaded" continue to work.
                primary_deck = decks[0]
                session.presentation_deck = PydanticPresentationDeck(
                    deck_id=primary_deck.id,
                    organization_id=str(primary_deck.organization_id),
                    filename=primary_deck.filename,
                    title=primary_deck.title,
                    description=primary_deck.description,
                    total_slides=primary_deck.total_slides,
                    storage_path=primary_deck.storage_path,
                    created_at=primary_deck.created_at,
                    updated_at=primary_deck.updated_at,
                )

                # Flatten every active deck's slides into a single list, capped
                # at MAX_SLIDES_PER_DECK per deck. Each slide retains its
                # ``deck_id``, so tool handlers can disambiguate collisions on
                # ``slide_number`` between decks.
                combined_slides: list[PydanticPresentationSlide] = []
                truncated_decks: list[tuple[str, int]] = []
                for deck in decks:
                    deck_slides = truncate_deck_slides(
                        deck.slides or [], MAX_SLIDES_PER_DECK
                    )
                    total_slide_count = len(deck.slides or [])
                    if total_slide_count > MAX_SLIDES_PER_DECK:
                        truncated_decks.append(
                            (deck.title, total_slide_count - MAX_SLIDES_PER_DECK)
                        )
                    for slide in deck_slides:
                        combined_slides.append(
                            PydanticPresentationSlide(
                                slide_id=slide.id,
                                deck_id=slide.deck_id,
                                slide_number=slide.slide_number,
                                image_url=slide.image_url,
                                title=slide.title,
                                content_summary=slide.content_summary,
                                key_points=slide.key_points or [],
                                visual_description=slide.visual_description or "",
                                topics=slide.topics or [],
                                use_case=slide.use_case or "",
                                is_active=bool(getattr(slide, "is_active", True)),
                                catalog_status=getattr(slide, "catalog_status", "active"),
                                playlist_group=getattr(slide, "playlist_group", None),
                                created_at=slide.created_at,
                            )
                        )

                session.presentation_slides = combined_slides

                logger.info(
                    "[PRESENTATION_META] ✓ Loaded %d slides across %d active "
                    "deck(s) (session %s)",
                    len(combined_slides),
                    len(decks),
                    session.call_id,
                )
                for deck_title, dropped in truncated_decks:
                    logger.info(
                        "[PRESENTATION_META] Deck %r truncated: %d slide(s) "
                        "dropped (cap=%d)",
                        deck_title,
                        dropped,
                        MAX_SLIDES_PER_DECK,
                    )

        except Exception as e:
            logger.error(
                "[PRESENTATION_META] ✗ Failed to load metadata for session %s: %s",
                session.call_id,
                str(e),
                exc_info=True
            )
            # Non-critical - continue without metadata

    async def _load_sales_agent_calendar_link(self, session: PhoneCallSession) -> None:
        """Load call-time sales agent config used by the voice session."""
        if not session.organization_id:
            logger.debug(
                "[CALENDAR_LINK] No organization_id for session %s, skipping calendar link load",
                session.call_id
            )
            session.metadata["phone_transport"] = "websocket"
            return

        try:
            sales_agent = await get_sales_agent_for_org(session.organization_id)

            configured_transport = (
                getattr(sales_agent, "phone_transport", None) or "websocket"
                if sales_agent
                else "websocket"
            )
            prompt_label = str(session.metadata.get("prompt_label") or "production").strip().lower()

            # Realtime is staging-only during rollout. This lets an org test the
            # new pipeline from its staging slug without changing live traffic.
            session.metadata["phone_transport"] = (
                "realtime-pipecat"
                if configured_transport == "realtime-pipecat" and prompt_label == "staging"
                else "websocket"
            )

            if sales_agent and sales_agent.calendar_link:
                session.calendar_link = sales_agent.calendar_link
                logger.info(
                    "[CALENDAR_LINK] ✓ Loaded custom calendar link for session %s: %s",
                    session.call_id,
                    session.calendar_link
                )
            else:
                logger.debug(
                    "[CALENDAR_LINK] No custom calendar link configured for org %s (session %s)",
                    session.organization_id,
                    session.call_id
                )

        except Exception as e:
            logger.warning(
                "[CALENDAR_LINK] Failed to load calendar link for session %s: %s",
                session.call_id,
                str(e)
            )
            # Non-critical - will fallback to system default
