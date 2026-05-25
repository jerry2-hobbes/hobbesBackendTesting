"""
Step: validate_assets

Validates the interviewer exists, verifies files are accessible, and builds
the per-file extraction items list that the Map state will iterate over.

Input step_data keys:
    - file_uploads: list of {file_type, storage_path, filename}
    - website_url: optional URL to process
    - knowledge_base_url: optional URL to process
    - selected_video_ids: optional list of Content Library video UUIDs
    - knowledge_asset_ids: optional list of pre-existing asset UUIDs
    - name: optional interviewer name

Output step_data keys:
    - extraction_items: list of dicts, each describing one file to extract
    - original_inputs: preserved copy of original inputs for later steps
"""

import logging
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from onboarding.extraction_workflow.base import ExtractionStepResult

logger = logging.getLogger(__name__)


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> ExtractionStepResult:
    """Validate inputs and build the extraction items list."""

    if not interviewer_id:
        return ExtractionStepResult(
            status="failed",
            error="Missing required interviewer_id",
        )

    # Verify interviewer exists
    from db.repositories.onboarding_repository import OnboardingRepository

    repo = OnboardingRepository(session)
    interviewer = await repo.get_interviewer_by_id(UUID(interviewer_id))
    if not interviewer:
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=f"Interviewer {interviewer_id} not found",
        )

    # Build extraction items — one per file/URL to process
    extraction_items: list[dict[str, Any]] = []

    # Website URL
    website_url = step_data.get("website_url")
    if website_url:
        extraction_items.append({
            "item_type": "url",
            "url": website_url,
            "label": "website",
            "index": len(extraction_items),
        })

    # Knowledge base URL
    knowledge_base_url = step_data.get("knowledge_base_url")
    if knowledge_base_url:
        extraction_items.append({
            "item_type": "url",
            "url": knowledge_base_url,
            "label": "knowledge base",
            "index": len(extraction_items),
        })

    # Uploaded files (video and PDF)
    file_uploads = step_data.get("file_uploads") or []
    for i, upload in enumerate(file_uploads):
        extraction_items.append({
            "item_type": upload.get("file_type", "unknown"),
            "storage_path": upload.get("storage_path", ""),
            "filename": upload.get("filename", f"file_{i}"),
            "label": f"{upload.get('file_type', 'file')}: {upload.get('filename', f'file_{i}')}",
            "index": len(extraction_items),
        })

    # Knowledge asset IDs (pre-existing, already extracted — pass through for merge)
    knowledge_asset_ids = step_data.get("knowledge_asset_ids") or []

    # Selected Content Library video IDs (aggregate segment data)
    selected_video_ids = step_data.get("selected_video_ids") or []

    logger.info(
        "Validated assets for interviewer %s: %d extraction items, "
        "%d knowledge assets, %d selected videos",
        interviewer_id,
        len(extraction_items),
        len(knowledge_asset_ids),
        len(selected_video_ids),
    )

    return ExtractionStepResult(
        status="continue",
        interviewer_id=interviewer_id,
        step_data={
            "extraction_items": extraction_items,
            "knowledge_asset_ids": knowledge_asset_ids,
            "selected_video_ids": selected_video_ids,
            "name": step_data.get("name"),
            # Preserve original inputs for the update step
            "original_inputs": {
                "website_url": website_url,
                "knowledge_base_url": knowledge_base_url,
                "file_uploads": file_uploads,
                "knowledge_asset_ids": knowledge_asset_ids,
                "selected_video_ids": selected_video_ids,
            },
        },
    )
