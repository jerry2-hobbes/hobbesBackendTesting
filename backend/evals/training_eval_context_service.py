"""Training context builder for custom evaluator generation.

This module turns the onboarding/interviewer training workspace into a compact
payload suitable for evaluator-generation prompts. It intentionally summarizes
structured training artifacts instead of passing raw documents to the LLM.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession


_MAX_TEXT = 1200
_MAX_LIST_ITEMS = 8
_MAX_DICT_ITEMS = 10


def _truncate_text(value: Any, *, max_chars: int = _MAX_TEXT) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _compact(value: Any, *, depth: int = 0) -> Any:
    """Recursively bound nested JSON-like data for prompt context."""
    if value is None:
        return None
    if isinstance(value, str):
        return _truncate_text(value)
    if isinstance(value, (int, float, bool)):
        return value
    if depth >= 3:
        return _truncate_text(value, max_chars=500)
    if isinstance(value, list):
        return [
            compacted
            for item in value[:_MAX_LIST_ITEMS]
            if (compacted := _compact(item, depth=depth + 1)) is not None
        ]
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in list(value.items())[:_MAX_DICT_ITEMS]:
            item_value = _compact(item, depth=depth + 1)
            if item_value is not None:
                compacted[str(key)] = item_value
        return compacted
    return _truncate_text(value, max_chars=500)


def _asset_summary(asset: Any) -> dict[str, Any]:
    return {
        "id": str(asset.id),
        "type": asset.asset_type,
        "title": asset.title or asset.filename or asset.url,
        "url_type": asset.url_type,
        "summary": _truncate_text(asset.summary, max_chars=500),
        "facets": _compact(asset.facets),
    }


def _video_summary(video: Any) -> dict[str, Any]:
    return {
        "id": str(video.id),
        "title": video.title or video.original_filename,
        "description": _truncate_text(video.description, max_chars=500),
        "status": video.status,
        "metadata": _compact(video.video_metadata),
    }


def _parse_uuid_list(values: list[Any]) -> list[UUID]:
    parsed: list[UUID] = []
    for value in values or []:
        try:
            parsed.append(UUID(str(value)))
        except (TypeError, ValueError):
            continue
    return parsed


class TrainingEvalContextService:
    """Loads interviewer/training context for custom-eval generation."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def build_context(
        self,
        *,
        organization_id: str,
        interviewer_id: str | UUID | None = None,
    ) -> dict[str, Any] | None:
        from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
        from db.repositories.onboarding_repository import OnboardingRepository
        from db.repositories.organization_video_repository import OrganizationVideoRepository

        org_uuid = UUID(str(organization_id))
        onboarding_repo = OnboardingRepository(self.session)

        if interviewer_id:
            interviewer = await onboarding_repo.get_interviewer_by_id(UUID(str(interviewer_id)))
            if not interviewer or str(interviewer.organization_id) != str(org_uuid):
                raise ValueError("Interviewer not found for organization")
        else:
            interviewer = await onboarding_repo.get_primary_interviewer_by_organization(org_uuid)

        if not interviewer:
            return None

        profile = getattr(interviewer, "knowledge_profile", None)
        knowledge_profile = getattr(profile, "knowledge_profile", None) or {}

        asset_summaries: list[dict[str, Any]] = []
        asset_ids = _parse_uuid_list(list(getattr(interviewer, "knowledge_asset_ids", None) or []))
        if asset_ids:
            assets = await KnowledgeAssetRepository(self.session).get_by_ids(asset_ids, org_uuid)
            asset_summaries = [_asset_summary(asset) for asset in assets[:_MAX_LIST_ITEMS]]

        video_summaries: list[dict[str, Any]] = []
        video_ids = _parse_uuid_list(list(getattr(interviewer, "selected_video_ids", None) or []))
        if video_ids:
            videos = await OrganizationVideoRepository(self.session).get_by_ids(video_ids)
            scoped_videos = [
                video for video in videos
                if str(getattr(video, "organization_id", "")) == str(org_uuid)
            ]
            video_summaries = [_video_summary(video) for video in scoped_videos[:_MAX_LIST_ITEMS]]

        return {
            "source": "onboarding_interviewer",
            "interviewer_id": str(interviewer.id),
            "organization_id": str(interviewer.organization_id),
            "name": interviewer.name,
            "description": _truncate_text(interviewer.description, max_chars=500),
            "processing_status": interviewer.processing_status,
            "prompt_status": interviewer.prompt_status,
            "last_prompt_profile_version": interviewer.last_prompt_profile_version,
            "website_url": interviewer.website_url,
            "knowledge_base_url": interviewer.knowledge_base_url,
            "synthesis": _compact(interviewer.synthesis),
            "facets": _compact(interviewer.facets),
            "interview_rubric": _compact(interviewer.interview_rubric),
            "video_overview": _compact(interviewer.video_overview),
            "knowledge_profile": {
                "id": str(profile.id) if profile else None,
                "version": getattr(profile, "version", None),
                "profile": _compact(knowledge_profile),
                "confidence_by_area": _compact(getattr(profile, "confidence_by_area", None)),
                "open_questions": _compact(getattr(profile, "open_questions", None)),
            },
            "assets": asset_summaries,
            "videos": video_summaries,
        }


def build_training_context_metadata(
    *,
    training_context: dict[str, Any] | None,
    optimization_goal: str | None = None,
    desired_outcome: str | None = None,
    target_audience: str | None = None,
) -> dict[str, Any]:
    if not training_context:
        return {
            "source": "manual_description",
            "optimization_goal": optimization_goal,
            "desired_outcome": desired_outcome,
            "target_audience": target_audience,
        }

    profile = training_context.get("knowledge_profile") or {}
    return {
        "source": "training_context",
        "interviewer_id": training_context.get("interviewer_id"),
        "knowledge_profile_id": profile.get("id"),
        "knowledge_profile_version": profile.get("version"),
        "training_snapshot_version": training_context.get("last_prompt_profile_version"),
        "optimization_goal": optimization_goal,
        "desired_outcome": desired_outcome,
        "target_audience": target_audience,
    }
