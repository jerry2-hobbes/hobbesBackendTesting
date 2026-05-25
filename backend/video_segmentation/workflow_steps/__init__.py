"""
Video segmentation workflow steps for AWS Step Functions.

Each step module exposes an ``execute`` coroutine with the signature::

    async def execute(
        session: AsyncSession,
        organization_id: str,
        video_id: str | None,
        config: dict,
        user_id: str | None,
        step_data: dict,
    ) -> SegmentationStepResult

The Lambda handler dispatches to these functions based on the ``step``
field in the Step Functions event payload.
"""

STEP_NAMES = [
    "validate_video",
    "suggest_segments",
    "create_segments",
    "generate_thumbnails",
    "generate_clips",
    "generate_metadata",
    "generate_dom_segments",
    "prompt_review",
    "mark_completed",
    "mark_failed",
]

__all__ = ["STEP_NAMES"]
