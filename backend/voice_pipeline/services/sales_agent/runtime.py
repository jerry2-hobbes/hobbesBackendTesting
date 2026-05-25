from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional
from uuid import UUID

from common.error_utils import describe_exception
from db.models.sales_agent import SalesAgent
from db.postgres.postgres_session import get_postgres_read_session
from db.repositories.presentation_repository import PresentationRepository
from services.langfuse_service import (
    get_org_sales_agent_prompt_name_candidates,
    get_prompt,
)
from voice_pipeline.content_variants import (
    humanize_playlist_group,
    normalize_playlist_group,
)
from voice_pipeline.core.models import MAX_SLIDES_PER_DECK, truncate_deck_slides
from voice_pipeline.prompts import (
    PromptConfig,
    get_overview_tour_section,
)
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService

logger = logging.getLogger(__name__)

# Regex patterns to identify runtime sections appended to org prompt snapshots.
# These sections are rebuilt from DB state and should not be treated as
# manually-edited prompt content.
_RUNTIME_SECTION_PATTERNS: list[re.Pattern[str]] = [
    # Presentation decks. Matches both the legacy single-deck header
    # ("## SALES PRESENTATION DECK: <title>") and the multi-deck header
    # ("## SALES PRESENTATION DECKS") introduced for multiple active decks.
    re.compile(
        r"(?m)^\s*##\s+SALES PRESENTATION DECKS?\b.*",
        re.DOTALL,
    ),
    # Video segment catalog: "# Video Segments"
    re.compile(
        r"(?m)^\s*#\s+Video Segments\b.*",
        re.DOTALL,
    ),
    # Product overview tour: "## PRODUCT OVERVIEW TOUR"
    re.compile(
        r"(?m)^\s*##\s+PRODUCT OVERVIEW TOUR\b.*",
        re.DOTALL,
    ),
    # Documentation catalog: "# Documentation Knowledge"
    re.compile(
        r"(?m)^\s*#\s+Documentation Knowledge\b.*",
        re.DOTALL,
    ),
]


async def _build_runtime_segment_catalog_section(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
) -> str:
    if not sales_agent or not sales_agent.organization_id:
        return ""

    use_all_videos = bool(getattr(sales_agent, "use_all_videos", True))
    if not use_all_videos:
        return ""

    try:
        org_uuid = UUID(str(sales_agent.organization_id))
    except (ValueError, TypeError):
        return ""

    video_search_service = LocalVideoSearchService()
    segment_catalog = await video_search_service.get_segment_catalog_for_organization(
        org_uuid
    )
    if not segment_catalog:
        return ""

    valid_segments = [
        seg for seg in segment_catalog if seg.get("segment_id") and seg.get("label")
    ]
    if not valid_segments:
        return ""

    parts: list[str] = []
    overview_segments = [
        seg for seg in valid_segments if seg.get("overview_position") is not None
    ]
    overview_segments.sort(key=lambda x: x.get("overview_position", 999))

    if overview_segments:
        parts.append(get_overview_tour_section(overview_segments, config=config))

    catalog_text = video_search_service.format_segment_catalog_for_prompt(valid_segments)
    if catalog_text:
        parts.append(catalog_text)

    return "\n\n".join(part.strip() for part in parts if part and part.strip())


def _resolve_runtime_deck_titles(decks: list[Any]) -> list[str]:
    """Return prompt/runtime display titles with duplicate deck names disambiguated."""
    resolved: list[str] = []
    seen_counts: dict[str, int] = {}
    used_titles: set[str] = set()
    for deck in decks:
        raw_title = (getattr(deck, "title", "") or "").strip() or "Untitled Deck"
        key = raw_title.casefold()
        count = seen_counts.get(key, 0) + 1
        candidate = raw_title if count == 1 else f"{raw_title} ({count})"
        while candidate.casefold() in used_titles:
            count += 1
            candidate = f"{raw_title} ({count})"
        seen_counts[key] = count
        used_titles.add(candidate.casefold())
        resolved.append(candidate)
    return resolved


def _format_runtime_presentation_section(decks: list[Any]) -> str:
    """Build the DB-backed presentation asset section appended to Langfuse prompts."""
    if not decks:
        return ""

    resolved_titles = _resolve_runtime_deck_titles(decks)
    total_available = sum(len(getattr(deck, "slides", None) or []) for deck in decks)
    total_included = 0
    deck_blocks: list[str] = []

    for deck, resolved_title in zip(decks, resolved_titles):
        deck_slides_all = list(getattr(deck, "slides", None) or [])
        deck_slides = truncate_deck_slides(deck_slides_all, MAX_SLIDES_PER_DECK)
        total_included += len(deck_slides)

        lines: list[str] = [f"### Deck: \"{resolved_title}\""]
        stored_total = getattr(deck, "total_slides", None)
        if isinstance(stored_total, int) and stored_total > 0:
            lines.append(f"({stored_total} total slide(s) in source file.)")

        dropped = max(len(deck_slides_all) - len(deck_slides), 0)
        if dropped > 0:
            lines.append(
                f"(Showing first {len(deck_slides)} slide(s); "
                f"{dropped} additional slide(s) omitted due to the per-deck cap.)"
            )

        grouped_slides: dict[str, list[Any]] = {}
        for slide in deck_slides:
            group_key = normalize_playlist_group(getattr(slide, "playlist_group", None)) or "general"
            grouped_slides.setdefault(group_key, []).append(slide)

        has_slide_groups = any(group_key != "general" for group_key in grouped_slides)
        for group_key in sorted(grouped_slides, key=lambda key: (key != "general", key)):
            if has_slide_groups:
                group_label = (
                    "Ungrouped Slides"
                    if group_key == "general"
                    else f"Slide Group: {humanize_playlist_group(group_key)}"
                )
                lines.append("")
                lines.append(f"#### {group_label}")

            for slide in grouped_slides[group_key]:
                slide_number = getattr(slide, "slide_number", None)
                slide_title = getattr(slide, "title", "") or ""
                topics = getattr(slide, "topics", None) or []
                use_case = getattr(slide, "use_case", "") or ""

                lines.append("")
                lines.append(f"Slide {slide_number}: {slide_title}")
                if topics:
                    lines.append(f"- Topics: {', '.join(topics)}")
                if use_case:
                    lines.append(f"- When to show: {use_case}")

        deck_blocks.append("\n".join(lines).rstrip())

    deck_word = "decks" if len(decks) != 1 else "deck"
    section_lines = [
        "## SALES PRESENTATION DECKS",
        "",
        (
            f"You have access to {len(decks)} active presentation {deck_word} "
            f"({total_included} slide(s) available in prompt; {total_available} total in source)."
        ),
        "",
        "Slides are reference-only until you call `show_presentation_slide`.",
        "Slide groups are separate from video segment groups; use them only to keep slide selection in a coherent lane.",
        "",
        "### Available Slides",
        "",
        "\n\n".join(deck_blocks),
    ]

    if len(decks) > 1:
        section_lines.extend([
            "",
            (
                "When multiple decks are active, pass the exact `deck_title` shown above "
                "to `show_presentation_slide` so the correct deck's slide is selected."
            ),
        ])

    return "\n".join(line for line in section_lines if line is not None).strip()


async def _build_runtime_presentation_section(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
) -> str:
    org_id = getattr(sales_agent, "organization_id", None) if sales_agent else None
    use_active_deck = (
        bool(getattr(sales_agent, "use_active_deck", True)) if sales_agent else False
    )

    if not sales_agent or not org_id or not use_active_deck:
        return ""

    try:
        org_uuid = UUID(str(org_id))
    except (ValueError, TypeError):
        return ""

    try:
        async with get_postgres_read_session() as session:
            presentation_repo = PresentationRepository(session)
            decks = await presentation_repo.get_active_decks_for_organization(
                organization_id=org_uuid,
                include_slides=True,
            )
    except Exception as exc:
        logger.warning("Failed to load active decks for org %s: %s", org_id, exc)
        return ""

    # Drop decks that have no slides loaded yet (e.g. still processing).
    decks_with_slides = [deck for deck in decks if getattr(deck, "slides", None)]
    if not decks_with_slides:
        return ""

    try:
        return _format_runtime_presentation_section(decks_with_slides)
    except Exception as exc:
        logger.warning(
            "Failed to build presentation section for org %s: %s",
            org_id,
            exc,
        )
        return ""


async def _build_runtime_documentation_catalog_section(
    sales_agent: Optional[SalesAgent],
) -> str:
    org_id = getattr(sales_agent, "organization_id", None) if sales_agent else None
    use_documentation = (
        bool(getattr(sales_agent, "use_documentation", False)) if sales_agent else False
    )
    documentation_instructions = (
        getattr(sales_agent, "documentation_instructions", None)
        if sales_agent
        else None
    )

    if not sales_agent or not org_id or not use_documentation:
        return ""

    try:
        org_uuid = UUID(str(org_id))
    except (ValueError, TypeError):
        return ""

    try:
        from voice_pipeline.services.documentation.service import (
            get_documentation_service,
        )

        docs_service = get_documentation_service()
        doc_catalog = await docs_service.get_documentation_catalog_for_organization(
            org_uuid
        )
    except Exception as exc:
        logger.warning(
            "Failed to load documentation catalog for org %s: %s",
            org_id,
            exc,
        )
        return ""

    if not doc_catalog:
        return ""

    catalog_text = docs_service.format_documentation_catalog_for_prompt(
        doc_catalog,
        include_quick_reference=False,
    )
    if documentation_instructions:
        catalog_text += (
            f"\n\n## Documentation Usage Instructions\n{documentation_instructions}"
        )
    return catalog_text.strip()


async def _org_prompt_snapshot_exists(
    organization_id: str | UUID,
    company_name: Optional[str],
    label: str = "production",
) -> bool:
    org_str = str(organization_id)
    for prompt_name in get_org_sales_agent_prompt_name_candidates(
        org_str,
        company_name=company_name,
    ):
        prompt = await asyncio.to_thread(
            get_prompt,
            prompt_name,
            label=label,
            cache_ttl_seconds=0,
        )
        if prompt:
            return True
    return False
def _load_existing_org_prompt_text(
    organization_id: str | UUID,
    company_name: Optional[str],
    label: str = "production",
) -> str:
    """Load the full text of the existing org prompt snapshot from Langfuse.

    Returns the compiled prompt text, or empty string if not found.
    """
    org_str = str(organization_id)
    for prompt_name in get_org_sales_agent_prompt_name_candidates(
        org_str,
        company_name=company_name,
    ):
        prompt = get_prompt(
            prompt_name,
            label=label,
            cache_ttl_seconds=0,
        )
        if not prompt:
            continue

        prompt_text = ""
        try:
            prompt_text = prompt.compile()
        except TypeError:
            prompt_text = ""
        except Exception as exc:
            logger.warning(
                "Failed to compile org prompt snapshot '%s' for runtime-section refresh: %s",
                prompt_name,
                exc,
            )
        if not prompt_text:
            for attr_name in ("prompt", "content", "text"):
                raw_value = getattr(prompt, attr_name, None)
                if isinstance(raw_value, str) and raw_value.strip():
                    prompt_text = raw_value
                    break

        if prompt_text:
            return prompt_text

    return ""


def _strip_runtime_sections(prompt_text: str) -> str:
    """Remove runtime-appended sections from a prompt snapshot.

    Runtime sections (presentation deck, video segment catalog, overview tour,
    documentation catalog) are appended at the end of the prompt during
    snapshot sync.  This helper strips them so that only the
    manually-curated / DB-driven base prompt remains.

    The patterns are applied from *earliest match first* so that the first
    runtime section found also removes everything after it (because each
    pattern uses ``re.DOTALL``).
    """
    if not prompt_text:
        return ""

    # Find the earliest match across all runtime patterns.
    earliest_start: int | None = None
    for pattern in _RUNTIME_SECTION_PATTERNS:
        match = pattern.search(prompt_text)
        if match:
            if earliest_start is None or match.start() < earliest_start:
                earliest_start = match.start()

    if earliest_start is not None:
        return prompt_text[:earliest_start].rstrip()

    return prompt_text
