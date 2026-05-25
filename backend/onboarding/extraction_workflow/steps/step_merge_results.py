"""
Step: merge_results

Merges per-file extraction results from the Map state output.
Also processes knowledge assets and selected Content Library videos
that were not part of the Map fan-out.

Input step_data keys:
    - map_output.extraction_results: list of per-file results from Map state
    - knowledge_asset_ids: list of pre-existing asset UUIDs
    - selected_video_ids: list of Content Library video UUIDs
    - original_inputs: preserved original inputs

Output step_data keys:
    - all_content: merged content dict
    - all_facets: merged and tagged facets dict
    - demo_video_facets: video-specific facets for demo context
"""

import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from onboarding.extraction_workflow.base import ExtractionStepResult

logger = logging.getLogger(__name__)


def _tag_facets(facets: Dict[str, Any], source_label: str) -> Dict[str, Any]:
    """Add source attribution to facets."""
    if not facets:
        return {}
    tagged = {}
    for key, value in facets.items():
        if isinstance(value, list):
            tagged[key] = [
                {**(item if isinstance(item, dict) else {"value": item}), "source": source_label}
                for item in value
            ]
        elif isinstance(value, dict):
            tagged[key] = {**value, "source": source_label}
        else:
            tagged[key] = value
    return tagged


def _merge_facets(base: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """Merge two facets dicts, concatenating lists and merging dicts."""
    merged = dict(base)
    for key, value in new.items():
        if key in merged:
            existing = merged[key]
            if isinstance(existing, list) and isinstance(value, list):
                merged[key] = existing + value
            elif isinstance(existing, dict) and isinstance(value, dict):
                merged[key] = {**existing, **value}
            else:
                merged[key] = value
        else:
            merged[key] = value
    return merged


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> ExtractionStepResult:
    """Merge all extraction results into unified content and facets."""
    all_content: Dict[str, Any] = {}
    all_facets: Dict[str, Any] = {}
    demo_video_facets: Dict[str, Any] = {}

    # 1) Merge Map state results (per-file extractions)
    map_output = step_data.get("map_output", {})
    extraction_results = map_output.get("extraction_results", [])

    successful_count = 0
    failed_count = 0

    for result in extraction_results:
        status = result.get("status", "failed")
        asset_info = result.get("asset_info", {})
        item_type = asset_info.get("item_type", "unknown")
        label = asset_info.get("label", f"asset_{asset_info.get('index', 0)}")
        index = asset_info.get("index", 0)

        if status == "failed":
            failed_count += 1
            error_msg = result.get("error", "Unknown error")
            all_content[f"{item_type}_{index}_error"] = {
                "filename": asset_info.get("filename", label),
                "error": error_msg,
            }
            logger.warning("Skipping failed extraction for %s: %s", label, error_msg)
            continue

        successful_count += 1
        extracted_content = result.get("extracted_content", {})
        facets = result.get("facets", {})

        # Build content key
        if item_type == "url":
            content_key = label  # "website" or "knowledge base"
        else:
            filename = asset_info.get("filename", f"file_{index}")
            storage_path = asset_info.get("storage_path", "")
            content_key = f"uploaded_{item_type}_{filename}_{storage_path[-8:]}"

        all_content[content_key] = extracted_content

        if facets:
            tagged = _tag_facets(facets, label)
            all_facets = _merge_facets(all_facets, tagged)
            if item_type == "video":
                demo_video_facets = _merge_facets(demo_video_facets, facets)

    # 2) Process selected Content Library videos (aggregate existing segment data)
    selected_video_ids = step_data.get("selected_video_ids") or []
    if selected_video_ids:
        try:
            video_overview = await _aggregate_video_segments(
                session, selected_video_ids, organization_id,
            )
            video_facets = _tag_facets(
                video_overview.get("facets", {}), "demo video",
            )
            all_facets = _merge_facets(all_facets, video_facets)
            demo_video_facets = _merge_facets(
                demo_video_facets,
                video_overview.get("facets", {}) or {},
            )
            all_content["video_overview"] = video_overview
        except Exception as e:
            logger.error("Failed to aggregate video segments: %s", e)
            all_content["video_overview_error"] = str(e)

    # 3) Process pre-existing knowledge assets (already extracted)
    knowledge_asset_ids = step_data.get("knowledge_asset_ids") or []
    if knowledge_asset_ids:
        try:
            from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
            from onboarding.services.knowledge_asset_training_expansion import (
                build_knowledge_asset_content_entries,
            )

            asset_repo = KnowledgeAssetRepository(session)
            parsed_ids = [UUID(str(aid)) for aid in knowledge_asset_ids]
            org_assets = await asset_repo.get_by_ids(
                parsed_ids, UUID(organization_id),
            )
            for i, asset in enumerate(org_assets):
                if asset.processing_status != "completed":
                    logger.warning("Skipping non-completed knowledge asset %s", asset.id)
                    continue
                content_entries = build_knowledge_asset_content_entries(asset, i)
                for content_key, content_value in content_entries.items():
                    all_content[content_key] = content_value
                asset_facets = asset.facets or {}
                if asset_facets:
                    source_label = asset.title or asset.filename or asset.url or f"asset_{i}"
                    tagged = _tag_facets(asset_facets, f"knowledge: {source_label}")
                    all_facets = _merge_facets(all_facets, tagged)
        except Exception as e:
            logger.error("Failed to process knowledge assets: %s", e)
            all_content["knowledge_assets_error"] = str(e)

    # 4) Add demo video facets as context
    if demo_video_facets:
        all_facets["demo_video_context"] = demo_video_facets

    logger.info(
        "Merged results: %d successful, %d failed, %d content keys, %d facet keys",
        successful_count, failed_count, len(all_content), len(all_facets),
    )

    return ExtractionStepResult(
        status="continue",
        interviewer_id=interviewer_id,
        step_data={
            **step_data,
            "all_content": all_content,
            "all_facets": all_facets,
            "demo_video_facets": demo_video_facets,
        },
    )


async def _aggregate_video_segments(
    session: AsyncSession,
    video_ids: List[str],
    organization_id: str,
) -> Dict[str, Any]:
    """Aggregate segment metadata for Content Library videos.

    Simplified version of InterviewerService._aggregate_video_segments
    for use inside a Lambda step.
    """
    from db.repositories.video_segment_repository import VideoSegmentRepository
    from db.repositories.organization_video_repository import OrganizationVideoRepository
    import google.genai as genai
    import os

    segment_repo = VideoSegmentRepository(session)
    video_repo = OrganizationVideoRepository(session)
    all_segments_text: list[str] = []

    parsed_ids = [UUID(str(vid)) for vid in video_ids]

    # Verify ownership and load segments
    for vid_id in parsed_ids:
        video = await video_repo.get_by_id(vid_id)
        if not video or str(video.organization_id) != organization_id:
            logger.warning("Skipping video %s — not found or wrong org", vid_id)
            continue

        segments = await segment_repo.get_segments_for_video(vid_id)
        for seg in segments:
            segment_text = f"Segment: {seg.title or 'Untitled'}\n"
            if seg.transcript:
                segment_text += f"Transcript: {seg.transcript}\n"
            if seg.description:
                segment_text += f"Description: {seg.description}\n"
            all_segments_text.append(segment_text)

    if not all_segments_text:
        return {"overview": "No segments found", "facets": {}}

    # Use Gemini to synthesize segment data into facets
    combined = "\n---\n".join(all_segments_text[:50])  # Cap at 50 segments

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return {"overview": combined[:5000], "facets": {}}

    client = genai.Client(api_key=api_key)
    prompt = f"""Analyze these video segments from product demos and extract key business information.

Segments:
{combined[:15000]}

Return a JSON object with: product, value_propositions, features, use_cases, target_audience, messaging.
Return ONLY valid JSON."""

    try:
        response = client.models.generate_content(
            model="gemini-3.1-pro-preview",
            contents=prompt,
        )
        import json
        text = response.text.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        facets = json.loads(text.strip())
        return {"overview": combined[:5000], "facets": facets}
    except Exception as e:
        logger.error("Failed to synthesize video segments: %s", e)
        return {"overview": combined[:5000], "facets": {}}
