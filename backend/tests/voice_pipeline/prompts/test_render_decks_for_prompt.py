"""Unit tests for the multi-deck prompt rendering helper."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from voice_pipeline.core.models import MAX_SLIDES_PER_DECK
from voice_pipeline.prompts import (
    render_decks_for_prompt,
    resolve_deck_display_titles,
)

pytestmark = pytest.mark.unit


def _make_slide(number: int, title: str = "", topics=None, use_case: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        slide_number=number,
        title=title or f"Slide {number} title",
        topics=topics or [],
        use_case=use_case or f"when-to-show {number}",
    )


def _make_deck(title: str, total_slides: int, slides: list | None = None) -> SimpleNamespace:
    if slides is None:
        slides = [_make_slide(i + 1) for i in range(total_slides)]
    return SimpleNamespace(
        id=uuid4(),
        title=title,
        total_slides=total_slides,
        slides=slides,
    )


class TestResolveDeckDisplayTitles:
    def test_unique_titles_pass_through(self) -> None:
        decks = [_make_deck("Pitch", 3), _make_deck("Pricing", 2)]
        assert resolve_deck_display_titles(decks) == ["Pitch", "Pricing"]

    def test_duplicate_titles_get_numeric_suffix(self) -> None:
        decks = [
            _make_deck("Pitch", 3),
            _make_deck("Pitch", 3),
            _make_deck("Pitch", 3),
        ]
        assert resolve_deck_display_titles(decks) == ["Pitch", "Pitch (2)", "Pitch (3)"]

    def test_duplicate_titles_are_case_insensitive(self) -> None:
        decks = [_make_deck("Pitch", 1), _make_deck("pitch", 1), _make_deck("PITCH", 1)]
        assert resolve_deck_display_titles(decks) == ["Pitch", "pitch (2)", "PITCH (3)"]

    def test_untitled_decks_get_placeholder_title(self) -> None:
        decks = [_make_deck("", 1), _make_deck("   ", 1)]
        assert resolve_deck_display_titles(decks) == [
            "Untitled Deck",
            "Untitled Deck (2)",
        ]


class TestRenderDecksForPrompt:
    def test_empty_deck_list_returns_empty_string(self) -> None:
        assert render_decks_for_prompt([]) == ""

    def test_single_deck_renders_title_and_slides(self) -> None:
        deck = _make_deck("Company Overview", 3)
        out = render_decks_for_prompt([deck])
        assert "## SALES PRESENTATION DECKS" in out
        assert '### Deck: "Company Overview"' in out
        # Each slide line appears
        for i in range(1, 4):
            assert f"Slide {i}:" in out

    def test_truncates_at_max_slides_per_deck(self) -> None:
        # 25 slides → only first 20 rendered, 21..25 omitted
        deck = _make_deck("Long Deck", 25)
        out = render_decks_for_prompt([deck])
        for i in range(1, MAX_SLIDES_PER_DECK + 1):
            assert f"Slide {i}:" in out
        # Slides beyond the cap are not rendered
        for dropped in range(MAX_SLIDES_PER_DECK + 1, 26):
            assert f"Slide {dropped}:" not in out
        # Helpful note to the reader/agent
        assert "omitted due to the per-deck cap" in out

    def test_multiple_decks_emit_multi_deck_guidance(self) -> None:
        decks = [_make_deck("Deck A", 2), _make_deck("Deck B", 2)]
        out = render_decks_for_prompt(decks)
        assert '### Deck: "Deck A"' in out
        assert '### Deck: "Deck B"' in out
        assert "deck_title" in out
        assert "pass the `deck_title`" in out

    def test_duplicate_titles_get_suffix_in_render(self) -> None:
        decks = [_make_deck("Pitch", 2), _make_deck("Pitch", 2)]
        out = render_decks_for_prompt(decks)
        assert '### Deck: "Pitch"' in out
        assert '### Deck: "Pitch (2)"' in out

    def test_slides_rendered_in_slide_number_order(self) -> None:
        slides = [
            _make_slide(3, title="Third"),
            _make_slide(1, title="First"),
            _make_slide(2, title="Second"),
        ]
        deck = _make_deck("Order Test", 3, slides=slides)
        out = render_decks_for_prompt([deck])
        first_idx = out.index("Slide 1:")
        second_idx = out.index("Slide 2:")
        third_idx = out.index("Slide 3:")
        assert first_idx < second_idx < third_idx

    def test_single_deck_omits_multi_deck_guidance(self) -> None:
        deck = _make_deck("Only", 1)
        out = render_decks_for_prompt([deck])
        assert "pass the `deck_title`" not in out

    def test_custom_slide_cap_overrides_default(self) -> None:
        deck = _make_deck("Small Cap", 5)
        out = render_decks_for_prompt([deck], slide_cap=2)
        assert "Slide 1:" in out
        assert "Slide 2:" in out
        assert "Slide 3:" not in out
        assert "omitted due to the per-deck cap" in out
