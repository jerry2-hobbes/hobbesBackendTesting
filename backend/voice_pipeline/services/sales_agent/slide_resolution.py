"""Helpers for resolving ``show_presentation_slide`` tool arguments.

With multiple active decks per organization, the ``slide_number`` alone is no
longer unique. This module centralises the logic tool handlers use to:

* detect how many distinct decks are loaded for the current session,
* enforce the ``deck_title`` parameter when multiple decks are active,
* resolve a ``(deck_title, slide_number)`` pair to a specific slide,
* and produce LLM-facing error messages that teach the agent to retry.

The two tool handler copies (``tool_handlers.py`` for Gemini Live and
``pipecat_tool_handlers.py`` for Pipecat) both call into this module so the
resolution rules stay in lockstep.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from uuid import UUID

from loguru import logger

from db.postgres.postgres_session import get_postgres_read_session
from db.repositories.presentation_repository import PresentationRepository
from voice_pipeline.core.models import PhoneCallSession
from voice_pipeline.prompts import resolve_deck_display_titles


@dataclass
class SlideResolution:
    """Outcome of a ``show_presentation_slide`` resolution attempt.

    Exactly one of ``slide`` or ``error`` is populated. When ``slide`` is set,
    ``deck_title`` and ``deck_id`` carry the resolved deck so the caller can
    surface them in the tool response for observability.
    """

    slide: Optional[Any] = None
    deck_title: Optional[str] = None
    deck_id: Optional[UUID] = None
    error: Optional[str] = None
    error_code: Optional[str] = None


async def _fetch_active_decks(
    session: PhoneCallSession,
) -> List[Any]:
    """Load every active deck for the session's organization.

    Returns an empty list when the organization identifier cannot be
    resolved or when the DB query fails — callers should treat the empty
    list as "no disambiguation possible".
    """
    org_identifier = (
        session.organization_id
        or session.metadata.get("organization_id")
        or session.metadata.get("org_id")
        or session.metadata.get("organizationId")
    )
    if not org_identifier:
        return []

    try:
        org_uuid = UUID(str(org_identifier))
    except (ValueError, TypeError):
        logger.warning(
            "[SLIDE_RESOLUTION] Invalid organization_id on session: {}",
            org_identifier,
        )
        return []

    try:
        async with get_postgres_read_session() as db_session:
            repo = PresentationRepository(db_session)
            return await repo.get_active_decks_for_organization(
                organization_id=org_uuid,
                include_slides=False,
            )
    except Exception as exc:
        logger.warning(
            "[SLIDE_RESOLUTION] Failed to fetch active decks for deck_title"
            " resolution: {}",
            exc,
        )
        return []


async def resolve_slide_for_tool_call(
    session: PhoneCallSession,
    slide_number: Any,
    requested_deck_title: Optional[str],
) -> SlideResolution:
    """Resolve a tool-call argument tuple to a single slide from the session.

    Contract:

    * ``slide_number`` must be a positive integer. Non-integers and missing
      values surface as ``invalid_slide_number`` / ``missing_slide_number``.
    * When the session has slides from only one distinct deck,
      ``requested_deck_title`` is ignored.
    * When the session has slides from two or more decks,
      ``requested_deck_title`` is required; the caller is told which deck
      titles are available.
    """
    if slide_number is None:
        return SlideResolution(
            error="slide_number parameter is required",
            error_code="missing_slide_number",
        )

    try:
        slide_number_int = int(slide_number)
    except (TypeError, ValueError):
        return SlideResolution(
            error=f"slide_number must be an integer, got {slide_number!r}",
            error_code="invalid_slide_number",
        )
    if slide_number_int < 1:
        return SlideResolution(
            error=f"slide_number must be >= 1, got {slide_number_int}",
            error_code="invalid_slide_number",
        )

    if not session.presentation_deck or not session.presentation_slides:
        return SlideResolution(
            error="No presentation deck is currently loaded for this organization",
            error_code="no_presentation_deck",
        )

    slides = list(session.presentation_slides)
    distinct_deck_ids = {
        getattr(slide, "deck_id", None)
        for slide in slides
        if getattr(slide, "deck_id", None) is not None
    }

    requested_title_norm = (requested_deck_title or "").strip()

    # Single-deck (or legacy) path: keep the original semantics exactly.
    if len(distinct_deck_ids) <= 1:
        target_slide = next(
            (s for s in slides if s.slide_number == slide_number_int),
            None,
        )
        if not target_slide:
            return SlideResolution(
                error=(
                    f"Slide {slide_number_int} not found. "
                    f"Available slides: 1-{len(slides)}"
                ),
                error_code="slide_not_found",
            )
        resolved_deck_title = (
            session.presentation_deck.title
            if session.presentation_deck is not None
            else None
        )
        resolved_deck_id = getattr(target_slide, "deck_id", None)
        return SlideResolution(
            slide=target_slide,
            deck_title=resolved_deck_title,
            deck_id=resolved_deck_id,
        )

    # Multi-deck path: we need deck titles (which the session does not
    # cache) to disambiguate. Fetch from the DB once per call.
    active_decks = await _fetch_active_decks(session)
    if not active_decks:
        # The DB either returned nothing or the fetch failed. Fall back to
        # first-match across the session's slides so we do not hard-error
        # on a transient DB issue; the agent will still get a usable slide.
        logger.warning(
            "[SLIDE_RESOLUTION] Multi-deck session but no decks returned "
            "from DB; falling back to first-match semantics"
        )
        target_slide = next(
            (s for s in slides if s.slide_number == slide_number_int),
            None,
        )
        if not target_slide:
            return SlideResolution(
                error=(
                    f"Slide {slide_number_int} not found across active decks."
                ),
                error_code="slide_not_found",
            )
        return SlideResolution(
            slide=target_slide,
            deck_title=getattr(session.presentation_deck, "title", None),
            deck_id=getattr(target_slide, "deck_id", None),
        )

    resolved_titles = resolve_deck_display_titles(active_decks)
    title_to_deck: Dict[str, Any] = {
        title.casefold(): deck
        for title, deck in zip(resolved_titles, active_decks)
    }

    if not requested_title_norm:
        available = ", ".join(f'"{title}"' for title in resolved_titles)
        return SlideResolution(
            error=(
                "Multiple decks are active. Pass the `deck_title` parameter "
                f"with one of: {available}."
            ),
            error_code="deck_title_required",
        )

    matched_deck = title_to_deck.get(requested_title_norm.casefold())
    if matched_deck is None:
        available = ", ".join(f'"{title}"' for title in resolved_titles)
        return SlideResolution(
            error=(
                f"deck_title '{requested_deck_title}' does not match any "
                f"active deck. Available decks: {available}."
            ),
            error_code="unknown_deck_title",
        )

    matched_deck_id = matched_deck.id
    matched_title = next(
        (
            title
            for title, deck in zip(resolved_titles, active_decks)
            if deck.id == matched_deck_id
        ),
        requested_deck_title,
    )

    deck_slides = [s for s in slides if s.deck_id == matched_deck_id]
    if not deck_slides:
        return SlideResolution(
            error=(
                f"Deck '{matched_title}' is active but its slides are not "
                f"loaded in this session yet."
            ),
            error_code="deck_slides_unavailable",
        )

    target_slide = next(
        (s for s in deck_slides if s.slide_number == slide_number_int),
        None,
    )
    if not target_slide:
        return SlideResolution(
            error=(
                f"Slide {slide_number_int} not found in deck '{matched_title}'. "
                f"Available slides: 1-{len(deck_slides)}."
            ),
            error_code="slide_not_found",
        )

    return SlideResolution(
        slide=target_slide,
        deck_title=matched_title,
        deck_id=matched_deck_id,
    )
