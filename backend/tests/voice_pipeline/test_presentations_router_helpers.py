"""Unit tests for presentation router helpers and shared slide utilities."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from uuid import uuid4

import pytest

from voice_pipeline.core.models import MAX_SLIDES_PER_DECK, truncate_deck_slides
from voice_pipeline.presentations_router import (
    NEW_UPLOAD_SLIDES_ACTIVE,
    SLIDE_STATUS_LIBRARY,
    SLIDE_STATUS_PENDING,
    _build_new_deck_slide_rows,
    _build_truncation_warning,
    _serialize_deck,
    _serialize_slide,
)

pytestmark = pytest.mark.unit


class TestBuildTruncationWarning:
    def test_under_cap_returns_none(self) -> None:
        assert _build_truncation_warning(MAX_SLIDES_PER_DECK - 1) is None

    def test_exactly_at_cap_returns_none(self) -> None:
        assert _build_truncation_warning(MAX_SLIDES_PER_DECK) is None

    def test_zero_or_negative_returns_none(self) -> None:
        # Fresh deck with total_slides=0 (still processing) should not warn.
        assert _build_truncation_warning(0) is None
        assert _build_truncation_warning(-5) is None

    def test_over_cap_returns_populated_warning(self) -> None:
        warning = _build_truncation_warning(MAX_SLIDES_PER_DECK + 5)
        assert warning is not None
        assert warning["exceeds_cap"] is True
        assert warning["cap"] == MAX_SLIDES_PER_DECK
        assert warning["total_slides"] == MAX_SLIDES_PER_DECK + 5
        assert str(MAX_SLIDES_PER_DECK) in warning["message"]

    def test_warning_message_has_correct_dropped_count(self) -> None:
        warning = _build_truncation_warning(MAX_SLIDES_PER_DECK + 7)
        assert warning is not None
        assert "7 slides dropped" in warning["message"]

    def test_warning_singular_noun_for_one_dropped_slide(self) -> None:
        warning = _build_truncation_warning(MAX_SLIDES_PER_DECK + 1)
        assert warning is not None
        assert "1 slide dropped" in warning["message"]


class TestSerializeDeck:
    def _sample_deck(self, **overrides):
        defaults = dict(
            id=uuid4(),
            organization_id=uuid4(),
            filename="deck.pptx",
            title="Sample Deck",
            description="Test deck",
            total_slides=5,
            storage_path="org/deck.pptx",
            is_active=True,
            created_at=dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc),
            updated_at=dt.datetime(2024, 1, 2, tzinfo=dt.timezone.utc),
        )
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_basic_fields_are_serialized(self) -> None:
        deck = self._sample_deck()
        data = _serialize_deck(deck)
        assert data["deck_id"] == str(deck.id)
        assert data["organization_id"] == str(deck.organization_id)
        assert data["filename"] == "deck.pptx"
        assert data["title"] == "Sample Deck"
        assert data["description"] == "Test deck"
        assert data["total_slides"] == 5
        assert data["storage_path"] == "org/deck.pptx"
        assert data["is_active"] is True

    def test_truncation_warning_null_when_within_cap(self) -> None:
        deck = self._sample_deck(total_slides=MAX_SLIDES_PER_DECK)
        data = _serialize_deck(deck)
        assert data["truncation_warning"] is None

    def test_truncation_warning_populated_when_over_cap(self) -> None:
        deck = self._sample_deck(total_slides=MAX_SLIDES_PER_DECK + 3)
        data = _serialize_deck(deck)
        assert data["truncation_warning"] is not None
        assert data["truncation_warning"]["exceeds_cap"] is True
        assert data["truncation_warning"]["total_slides"] == MAX_SLIDES_PER_DECK + 3


class TestSerializeSlide:
    def test_basic_fields_are_serialized(self) -> None:
        slide_id = uuid4()
        deck_id = uuid4()
        slide = SimpleNamespace(
            id=slide_id,
            deck_id=deck_id,
            slide_number=3,
            title="Security overview",
            content_summary="Explains security controls.",
            key_points=["SOC 2", "SSO"],
            visual_description="Architecture diagram",
            topics=["security"],
            use_case="Security questions",
            image_url="https://example.com/slide.png",
            is_active=False,
            catalog_status=SLIDE_STATUS_LIBRARY,
            created_at=dt.datetime(2024, 1, 3, tzinfo=dt.timezone.utc),
        )

        data = _serialize_slide(slide)

        assert data["slide_id"] == str(slide_id)
        assert data["id"] == str(slide_id)
        assert data["deck_id"] == str(deck_id)
        assert data["slide_number"] == 3
        assert data["title"] == "Security overview"
        assert data["is_active"] is False
        assert data["catalog_status"] == SLIDE_STATUS_LIBRARY

    def test_legacy_inactive_slide_serializes_as_library(self) -> None:
        slide = SimpleNamespace(
            id=uuid4(),
            deck_id=uuid4(),
            slide_number=1,
            title="Legacy inactive",
            content_summary="Stored before catalog_status existed.",
            key_points=[],
            visual_description="",
            topics=[],
            use_case="",
            image_url="https://example.com/slide.png",
            is_active=False,
            created_at=dt.datetime(2024, 1, 3, tzinfo=dt.timezone.utc),
        )

        data = _serialize_slide(slide)

        assert data["is_active"] is False
        assert data["catalog_status"] == SLIDE_STATUS_LIBRARY


class TestBuildNewDeckSlideRows:
    def test_new_upload_slides_default_to_staged(self) -> None:
        deck_id = uuid4()
        slides = [
            SimpleNamespace(
                slide_number=1,
                image_url="https://example.com/slide-1.png",
                title="Intro",
                content_summary="Intro summary",
                key_points=["Point one"],
                visual_description="Title slide",
                topics=["overview"],
                use_case="Opening context",
            ),
            SimpleNamespace(
                slide_number=2,
                image_url="https://example.com/slide-2.png",
                title="Details",
                content_summary="Details summary",
                key_points=[],
                visual_description="Chart",
                topics=["details"],
                use_case="Follow-up context",
            ),
        ]

        rows = _build_new_deck_slide_rows(deck_id, slides)

        assert len(rows) == 2
        assert rows[0]["deck_id"] == deck_id
        assert rows[0]["title"] == "Intro"
        assert rows[0]["is_active"] is NEW_UPLOAD_SLIDES_ACTIVE
        assert rows[0]["is_active"] is False
        assert rows[0]["catalog_status"] == SLIDE_STATUS_PENDING
        assert rows[1]["is_active"] is False
        assert rows[1]["catalog_status"] == SLIDE_STATUS_PENDING


class TestTruncateDeckSlides:
    def test_empty_input_returns_empty_list(self) -> None:
        assert truncate_deck_slides([]) == []

    def test_none_input_returns_empty_list(self) -> None:
        assert truncate_deck_slides(None) == []

    def test_slides_are_sorted_by_slide_number(self) -> None:
        slides = [
            SimpleNamespace(slide_number=3),
            SimpleNamespace(slide_number=1),
            SimpleNamespace(slide_number=2),
        ]
        result = truncate_deck_slides(slides)
        assert [s.slide_number for s in result] == [1, 2, 3]

    def test_truncates_to_cap(self) -> None:
        slides = [SimpleNamespace(slide_number=i) for i in range(1, 31)]
        result = truncate_deck_slides(slides, cap=5)
        assert [s.slide_number for s in result] == [1, 2, 3, 4, 5]

    def test_default_cap_is_max_slides_per_deck(self) -> None:
        slides = [SimpleNamespace(slide_number=i) for i in range(1, MAX_SLIDES_PER_DECK + 5)]
        result = truncate_deck_slides(slides)
        assert len(result) == MAX_SLIDES_PER_DECK

    def test_none_items_are_skipped(self) -> None:
        slides = [
            SimpleNamespace(slide_number=1),
            None,
            SimpleNamespace(slide_number=2),
        ]
        result = truncate_deck_slides(slides)
        assert [s.slide_number for s in result] == [1, 2]
