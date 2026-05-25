"""
Step: update_interviewer

Persists all extraction and synthesis results to the database:
- Updates interviewer record with content, facets, synthesis, rubric
- Creates org-level knowledge asset records
- Seeds the canonical knowledge profile

Input step_data keys:
    - all_content, all_facets, demo_video_facets, synthesis
    - original_inputs (website_url, knowledge_base_url, file_uploads, etc.)
    - name: optional interviewer name

Output step_data keys:
    - (unchanged — pass-through for mark_completed)
"""

import logging
from typing import Any, Dict, List, Optional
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
    """Persist extraction results to DB and seed knowledge profile."""

    if not interviewer_id:
        return ExtractionStepResult(
            status="failed",
            error="Missing interviewer_id in update step",
        )

    all_content = step_data.get("all_content", {})
    all_facets = step_data.get("all_facets", {})
    demo_video_facets = step_data.get("demo_video_facets", {})
    synthesis = step_data.get("synthesis", {})
    original_inputs = step_data.get("original_inputs", {})
    name = step_data.get("name")

    try:
        from db.repositories.onboarding_repository import OnboardingRepository
        from onboarding.services.interviewer_service import InterviewerService
        from onboarding.services.knowledge_profile_service import KnowledgeProfileService

        repo = OnboardingRepository(session)

        # Derive name from content if not provided
        service = InterviewerService(session)
        derived_name = service._derive_name(
            all_content,
            all_facets,
            synthesis=synthesis,
            provided_name=name,
        )

        # Generate rubric from facets
        rubric = service._generate_rubric_from_facets(
            all_facets,
            synthesis=synthesis,
            demo_video_facets=demo_video_facets,
            website_url=original_inputs.get("website_url"),
            knowledge_base_url=original_inputs.get("knowledge_base_url"),
            file_uploads=original_inputs.get("file_uploads"),
            knowledge_asset_ids=original_inputs.get("knowledge_asset_ids"),
            selected_video_ids=original_inputs.get("selected_video_ids"),
        )

        # Pop video_overview from content (stored separately)
        video_overview = all_content.pop("video_overview", None)

        # Update interviewer record
        await repo.update_interviewer(
            UUID(interviewer_id),
            processing_status="completed",
            processing_error=None,
            extracted_content=all_content,
            facets=all_facets,
            synthesis=synthesis,
            interview_rubric=rubric,
            name=derived_name,
            video_overview=video_overview,
        )
        await session.commit()

        # Seed knowledge profile
        interviewer = await repo.get_interviewer_by_id(UUID(interviewer_id))
        if interviewer:
            profile_service = KnowledgeProfileService(session)
            knowledge_asset_ids = [
                UUID(str(asset_id))
                for asset_id in (interviewer.knowledge_asset_ids or [])
            ]
            await profile_service.seed_from_interviewer(
                UUID(interviewer_id),
                created_by_user_id=UUID(user_id) if user_id else None,
                knowledge_asset_ids=knowledge_asset_ids,
                trigger_type="initial_upload",
            )
            await session.commit()

        logger.info("Updated interviewer %s with extraction results", interviewer_id)

        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            step_data=step_data,
        )

    except Exception as e:
        logger.error("Failed to update interviewer %s: %s", interviewer_id, e, exc_info=True)
        await session.rollback()
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=f"Failed to update interviewer: {e}",
            step_data=step_data,
        )
