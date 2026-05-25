from types import SimpleNamespace

from video_segmentation.segmentation_router_models import SegmentCatalogUpdateInput
from voice_pipeline.content_variants import resolve_segment_playlist_group
from voice_pipeline.presentations_router import SlideCatalogUpdateInput
from voice_pipeline.services.sales_agent.runtime import _format_runtime_presentation_section


def test_explicit_segment_group_clear_does_not_fall_back_to_source_group() -> None:
    segment = {
        "custom_metadata": {"playlist_group": None},
        "video_metadata": {"playlist_group": "Source Lane"},
    }

    assert resolve_segment_playlist_group(segment) is None


def test_segment_catalog_update_accepts_group_only_action() -> None:
    update = SegmentCatalogUpdateInput(
        segment_id="00000000-0000-0000-0000-000000000001",
        action="update_group",
        target_playlist_group="Product Overview",
    )

    assert update.action == "update_group"
    assert update.target_playlist_group == "Product Overview"


def test_slide_catalog_update_accepts_lifecycle_status_and_group() -> None:
    update = SlideCatalogUpdateInput(
        slide_id="00000000-0000-0000-0000-000000000001",
        catalog_status="ignored",
        target_playlist_group="Product Overview",
    )

    assert update.catalog_status == "ignored"
    assert update.target_playlist_group == "Product Overview"


def test_runtime_presentation_section_groups_slides_independently() -> None:
    deck = SimpleNamespace(
        title="Demo Deck",
        total_slides=3,
        slides=[
            SimpleNamespace(
                slide_number=1,
                title="Overview",
                topics=["overview"],
                use_case="Open with the product overview.",
                playlist_group="Product Overview",
            ),
            SimpleNamespace(
                slide_number=2,
                title="Pricing",
                topics=["pricing"],
                use_case="Use for pricing questions.",
                playlist_group="Pricing",
            ),
        ],
    )

    section = _format_runtime_presentation_section([deck])

    assert "Slide Group: Product Overview" in section
    assert "Slide Group: Pricing" in section
    assert "Slide groups are separate from video segment groups" in section
    assert "Slide 1: Overview" in section
    assert "Slide 2: Pricing" in section
