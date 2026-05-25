"""
Step: run_synthesis

Runs cross-document synthesis using Claude to merge facets from all assets
into a unified company/product profile.

Input step_data keys:
    - all_content: merged content dict from merge_results
    - all_facets: merged facets dict from merge_results

Output step_data keys:
    - synthesis: synthesis result from Claude
"""

import logging
from typing import Any, Optional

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
    """Run cross-document synthesis on merged content and facets."""
    all_content = step_data.get("all_content", {})
    all_facets = step_data.get("all_facets", {})

    if not all_content and not all_facets:
        logger.warning("No content or facets to synthesize for interviewer %s", interviewer_id)
        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            step_data={**step_data, "synthesis": {}},
        )

    try:
        from onboarding.services.synthesis_service import AssetSynthesisService

        synthesis_service = AssetSynthesisService()
        synthesis = await synthesis_service.synthesize(all_content, all_facets)

        logger.info("Synthesis completed for interviewer %s", interviewer_id)

        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            step_data={**step_data, "synthesis": synthesis},
        )

    except Exception as e:
        logger.error("Synthesis failed for interviewer %s: %s", interviewer_id, e)
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=f"Synthesis failed: {e}",
            step_data=step_data,
        )
