"""Unit tests for :mod:`voice_pipeline.services.sales_agent.slide_resolution`."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from voice_pipeline.core.models import PhoneCallSession, PhoneCallStatus
from voice_pipeline.services.sales_agent import slide_resolution
from voice_pipeline.services.sales_agent.slide_resolution import (
    SlideResolution,
    resolve_slide_for_tool_call,
)

pytestmark = pytest.mark.unit


def _pydantic_slide(slide_number: int, deck_id: UUID) -> SimpleNamespace:
    """A Pydantic-shaped slide proxy (only the fields tool handlers read)."""
    return SimpleNamespace(
        slide_id=uuid4(),
        deck_id=deck_id,
        slide_number=slide_number,
        image_url=f"https://example.com/slide-{slide_number}.png",
        title=f"Slide {slide_number}",
        content_summary=f"summary {slide_number}",
        key_points=[f"kp {slide_number}"],
        visual_description=f"visual {slide_number}",
        topics=[f"topic {slide_number}"],
        use_case=f"case {slide_number}",
    )


def _make_session(
    decks: list[tuple[UUID, str]],
    slides_per_deck: dict[UUID, list[int]],
    organization_id: str | None = None,
) -> PhoneCallSession:
    """Build a session with the given decks' slides loaded into state.

    ``decks`` is a list of ``(deck_id, deck_title)``. The first deck becomes
    ``session.presentation_deck`` (primary). ``slides_per_deck`` maps deck_id
    to the slide numbers that should be in ``session.presentation_slides``.
    """
    session = PhoneCallSession(
        call_id=uuid4(),
        organization_id=organization_id or str(uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"organization_id": organization_id or str(uuid4())},
    )

    if not decks:
        return session

    primary_id, primary_title = decks[0]
    session.presentation_deck = SimpleNamespace(
        deck_id=primary_id,
        title=primary_title,
        total_slides=len(slides_per_deck.get(primary_id, [])),
    )

    flat: list[SimpleNamespace] = []
    for deck_id, _ in decks:
        for number in slides_per_deck.get(deck_id, []):
            flat.append(_pydantic_slide(number, deck_id))
    session.presentation_slides = flat
    return session


def _patch_active_decks(monkeypatch: pytest.MonkeyPatch, decks: list[SimpleNamespace]):
    async def _fake_fetch(_session):
        return decks

    monkeypatch.setattr(slide_resolution, "_fetch_active_decks", _fake_fetch)


@pytest.mark.asyncio
async def test_missing_slide_number_returns_error() -> None:
    session = _make_session([], {})
    result = await resolve_slide_for_tool_call(session, None, None)
    assert isinstance(result, SlideResolution)
    assert result.slide is None
    assert result.error_code == "missing_slide_number"


@pytest.mark.asyncio
async def test_non_integer_slide_number_returns_error() -> None:
    session = _make_session([], {})
    result = await resolve_slide_for_tool_call(session, "abc", None)
    assert result.error_code == "invalid_slide_number"


@pytest.mark.asyncio
async def test_negative_slide_number_returns_error() -> None:
    session = _make_session([], {})
    result = await resolve_slide_for_tool_call(session, 0, None)
    assert result.error_code == "invalid_slide_number"


@pytest.mark.asyncio
async def test_no_presentation_deck_returns_error() -> None:
    session = _make_session([], {})
    result = await resolve_slide_for_tool_call(session, 1, None)
    assert result.error_code == "no_presentation_deck"


@pytest.mark.asyncio
async def test_single_deck_resolves_by_slide_number_ignoring_deck_title() -> None:
    deck_id = uuid4()
    session = _make_session(
        decks=[(deck_id, "Only Deck")],
        slides_per_deck={deck_id: [1, 2, 3]},
    )
    # deck_title passed but should be ignored for single-deck case
    result = await resolve_slide_for_tool_call(session, 2, "ignored title")
    assert result.error is None
    assert result.slide is not None
    assert result.slide.slide_number == 2
    assert result.deck_title == "Only Deck"
    assert result.deck_id == deck_id


@pytest.mark.asyncio
async def test_single_deck_missing_slide_returns_not_found() -> None:
    deck_id = uuid4()
    session = _make_session(
        decks=[(deck_id, "Only Deck")],
        slides_per_deck={deck_id: [1, 2]},
    )
    result = await resolve_slide_for_tool_call(session, 99, None)
    assert result.error_code == "slide_not_found"


@pytest.mark.asyncio
async def test_multi_deck_without_deck_title_requests_disambiguation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pricing")],
        slides_per_deck={a_id: [1, 2], b_id: [1, 2]},
    )
    _patch_active_decks(
        monkeypatch,
        [
            SimpleNamespace(id=a_id, title="Pitch"),
            SimpleNamespace(id=b_id, title="Pricing"),
        ],
    )

    result = await resolve_slide_for_tool_call(session, 1, None)
    assert result.error_code == "deck_title_required"
    assert "Pitch" in (result.error or "")
    assert "Pricing" in (result.error or "")


@pytest.mark.asyncio
async def test_multi_deck_resolves_to_matching_deck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pricing")],
        slides_per_deck={a_id: [1, 2], b_id: [1, 2]},
    )
    _patch_active_decks(
        monkeypatch,
        [
            SimpleNamespace(id=a_id, title="Pitch"),
            SimpleNamespace(id=b_id, title="Pricing"),
        ],
    )

    result = await resolve_slide_for_tool_call(session, 1, "Pricing")
    assert result.error is None
    assert result.deck_id == b_id
    assert result.slide is not None
    assert result.slide.slide_number == 1
    # Returned slide belongs to deck B
    assert result.slide.deck_id == b_id


@pytest.mark.asyncio
async def test_multi_deck_unknown_title_lists_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pricing")],
        slides_per_deck={a_id: [1], b_id: [1]},
    )
    _patch_active_decks(
        monkeypatch,
        [
            SimpleNamespace(id=a_id, title="Pitch"),
            SimpleNamespace(id=b_id, title="Pricing"),
        ],
    )

    result = await resolve_slide_for_tool_call(session, 1, "Nonexistent")
    assert result.error_code == "unknown_deck_title"
    assert "Pitch" in (result.error or "")


@pytest.mark.asyncio
async def test_multi_deck_duplicate_titles_match_via_suffix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pitch")],
        slides_per_deck={a_id: [1, 2], b_id: [1, 2]},
    )
    _patch_active_decks(
        monkeypatch,
        [
            SimpleNamespace(id=a_id, title="Pitch"),
            SimpleNamespace(id=b_id, title="Pitch"),
        ],
    )

    # "Pitch" → first deck; "Pitch (2)" → second deck.
    first = await resolve_slide_for_tool_call(session, 2, "Pitch")
    assert first.deck_id == a_id
    second = await resolve_slide_for_tool_call(session, 2, "Pitch (2)")
    assert second.deck_id == b_id


@pytest.mark.asyncio
async def test_multi_deck_case_insensitive_title_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pricing")],
        slides_per_deck={a_id: [1], b_id: [1]},
    )
    _patch_active_decks(
        monkeypatch,
        [
            SimpleNamespace(id=a_id, title="Pitch"),
            SimpleNamespace(id=b_id, title="Pricing"),
        ],
    )

    result = await resolve_slide_for_tool_call(session, 1, "pRiCiNg")
    assert result.error is None
    assert result.deck_id == b_id


@pytest.mark.asyncio
async def test_multi_deck_db_failure_falls_back_to_first_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = uuid4(), uuid4()
    session = _make_session(
        decks=[(a_id, "Pitch"), (b_id, "Pricing")],
        slides_per_deck={a_id: [1], b_id: [1]},
    )
    # Simulate DB returning no decks (transient error or empty)
    _patch_active_decks(monkeypatch, [])

    result = await resolve_slide_for_tool_call(session, 1, "Pitch")
    # Falls back to first-match across session slides; we should still find a slide
    assert result.error is None
    assert result.slide is not None
    assert result.slide.slide_number == 1
