"""
Gap-driven training session service.

When an org admin clicks "Answer in training" on any active non-config_change
knowledge gap, this service bootstraps a focused training session against the
organization's primary onboarding interviewer. The session asks one focused
question (built from the gap's topic, summary, type, and evidence) and tracks
the gap id on the session row so completion paths can mark the gap resolved
with training-session attribution.
When the user attaches a source first, the service snapshots one completed
document/URL asset or one ready video segment into the session rubric; it never
attaches whole videos to this interview path.

Lives in the onboarding namespace (training-session machinery is owned here)
but operates on a knowledge-gap input. The router calls this service; the
service does not know about the router. Response model is owned here so the
service is the single source of truth — the router imports the schema.
"""

import logging
from typing import Any, Literal, Optional
from uuid import UUID as _UUID

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.video_segment_repository import VideoSegmentRepository

from ..schemas import SidebarKnowledge, TopicSummary
from .interview_engine import AdaptiveInterviewEngine
from .rubric_helpers import (
    build_focused_open_question_rubric,
    build_sidebar_for_interviewer,
    extract_topic_summaries,
)

logger = logging.getLogger(__name__)

_MAX_ASSET_SUMMARY_CHARS = 1_000
_MAX_ASSET_TEXT_CHARS = 6_000
_MAX_ASSET_LIST_ITEMS = 12
_MAX_ASSET_DICT_ITEMS = 20
_MAX_ASSET_COMPACT_DEPTH = 4

# Human-readable labels for non-UQ gap categories, surfaced in the focused
# question text shown to the interviewer LLM. Kept in sync with the literal
# set in db/models/knowledge_gap.py (_FINDING_TYPES). unanswered_question is
# omitted because that branch uses the legacy topic+summary phrasing.
CATEGORY_LABELS: dict[str, str] = {
    "missing_knowledge": "Missing knowledge",
    "repeated_question": "Repeated question",
    "segment_mismatch": "Segment mismatch",
    "user_dissatisfaction": "User dissatisfaction",
}


def _truncate_text(value: Any, *, max_chars: int) -> str:
    text = str(value or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _compact_asset_value(
    value: Any,
    *,
    depth: int = 0,
    max_chars: int = _MAX_ASSET_TEXT_CHARS,
) -> Any:
    """Bound uploaded-asset context before persisting it on the session rubric."""
    if value is None or depth > _MAX_ASSET_COMPACT_DEPTH:
        return None
    if isinstance(value, (str, int, float, bool)):
        return _truncate_text(value, max_chars=max_chars) if isinstance(value, str) else value
    if isinstance(value, list):
        compacted_items: list[Any] = []
        for item in value[:_MAX_ASSET_LIST_ITEMS]:
            compacted = _compact_asset_value(
                item, depth=depth + 1, max_chars=max_chars
            )
            if compacted is not None:
                compacted_items.append(compacted)
        return compacted_items
    if isinstance(value, dict):
        compacted: dict[str, Any] = {}
        for key, item in list(value.items())[:_MAX_ASSET_DICT_ITEMS]:
            item_value = _compact_asset_value(
                item, depth=depth + 1, max_chars=max_chars
            )
            if item_value is not None:
                compacted[str(key)] = item_value
        return compacted
    return _truncate_text(value, max_chars=max_chars)


def _has_asset_context(asset: Any) -> bool:
    return bool(asset.summary or asset.facets or asset.extracted_content)


def _has_segment_context(segment: Any) -> bool:
    return bool(
        segment.label
        or segment.description
        or segment.speech_transcript
        or segment.visual_description
        or segment.scene_text
        or segment.ai_context
    )


def _format_timestamp(seconds: Any) -> str:
    try:
        total_seconds = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        total_seconds = 0
    minutes, remainder = divmod(total_seconds, 60)
    return f"{minutes}:{remainder:02d}"


def _build_gap_training_source_context(
    *,
    assets: list[Any],
    video_segments: list[Any],
) -> dict[str, Any] | None:
    if not assets and not video_segments:
        return None
    sources: list[dict[str, Any]] = []
    for asset in assets:
        title = asset.title or asset.filename or asset.url or str(asset.id)
        sources.append(
            {
                "source_type": "knowledge_asset",
                "id": str(asset.id),
                "type": asset.asset_type,
                "url_type": getattr(asset, "url_type", None),
                "title": _truncate_text(title, max_chars=300),
                "summary": _truncate_text(
                    asset.summary or "", max_chars=_MAX_ASSET_SUMMARY_CHARS
                ),
                "facets": _compact_asset_value(
                    asset.facets or {}, max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "context": _compact_asset_value(
                    asset.extracted_content or {}, max_chars=_MAX_ASSET_TEXT_CHARS
                ),
            }
        )
    for segment in video_segments:
        video = segment.organization_video
        video_title = (
            getattr(video, "title", None)
            or getattr(video, "original_filename", None)
            or str(segment.organization_video_id)
        )
        segment_title = (
            segment.label
            or segment.description
            or f"{video_title} [{_format_timestamp(segment.start_time_seconds)}-"
            f"{_format_timestamp(segment.end_time_seconds)}]"
        )
        sources.append(
            {
                "source_type": "video_segment",
                "id": str(segment.id),
                "video_id": str(segment.organization_video_id),
                "title": _truncate_text(segment_title, max_chars=300),
                "video_title": _truncate_text(video_title, max_chars=300),
                "start_time": segment.start_time_seconds,
                "end_time": segment.end_time_seconds,
                "description": _truncate_text(
                    segment.description or "", max_chars=_MAX_ASSET_SUMMARY_CHARS
                ),
                "speech_transcript": _truncate_text(
                    segment.speech_transcript or "", max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "visual_description": _truncate_text(
                    segment.visual_description or "", max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "scene_text": _truncate_text(
                    segment.scene_text or "", max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "ai_context": _truncate_text(
                    segment.ai_context or "", max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "tags": _compact_asset_value(
                    segment.tags or [], max_chars=_MAX_ASSET_TEXT_CHARS
                ),
                "content_type": segment.content_type,
            }
        )
    return {
        "knowledge_asset_ids": [str(asset.id) for asset in assets],
        "video_segment_ids": [str(segment.id) for segment in video_segments],
        "sources": sources,
    }


class AttachedTrainingSource(BaseModel):
    """Display-safe confirmation of a source attached to a focused interview."""

    source_type: Literal["knowledge_asset", "video_segment"]
    id: _UUID
    title: str
    label: str


def _attached_source_label(source: dict[str, Any]) -> str:
    if source.get("source_type") == "video_segment":
        return "Video segment"

    asset_type = str(source.get("type") or "").strip()
    url_type = str(source.get("url_type") or "").strip()
    if asset_type == "url":
        if url_type == "documentation":
            return "URL - Documentation"
        if url_type == "landing_page":
            return "URL - Landing Page"
        return "URL"
    if asset_type == "pdf":
        return "PDF"
    if asset_type == "markdown":
        return "Markdown"
    if asset_type == "text":
        return "Text"
    return "Knowledge asset"


def _build_attached_source_response(
    gap_training_context: dict[str, Any] | None,
) -> list[AttachedTrainingSource]:
    """Return only display metadata; keep source text/transcripts server-side."""
    if not gap_training_context:
        return []
    sources = gap_training_context.get("sources") or []
    if not isinstance(sources, list):
        return []

    attached_sources: list[AttachedTrainingSource] = []
    for source in sources[:1]:
        if not isinstance(source, dict):
            continue
        source_type = source.get("source_type")
        if source_type not in {"knowledge_asset", "video_segment"}:
            continue
        try:
            source_id = _UUID(str(source.get("id")))
        except (TypeError, ValueError):
            logger.warning("Skipping attached source with invalid id: %r", source)
            continue
        title = _truncate_text(
            source.get("title") or "Untitled source",
            max_chars=300,
        )
        attached_sources.append(
            AttachedTrainingSource(
                source_type=source_type,
                id=source_id,
                title=title,
                label=_attached_source_label(source),
            )
        )
    return attached_sources


class StartTrainingSessionResponse(BaseModel):
    """
    Bootstrap payload returned to the FE after creating a focused gap session.

    Mirrors the public ``PublicStartInterviewResponse`` shape so the existing
    chat UI can render directly off it via ``usePublicInterview(token, seed)``
    without a second resolve/start round-trip.
    """

    interviewer_token: str
    interviewer_name: Optional[str] = None
    interviewer_description: Optional[str] = None
    session_id: _UUID
    first_question: str
    suggested_answers: list[str] = Field(default_factory=list)
    suggestion_selection_type: str = "single"
    total_topics: int = 0
    current_topic_index: int = 0
    topics: list[TopicSummary] = Field(default_factory=list)
    topic_confidence: dict[str, float] = Field(default_factory=dict)
    sidebar_knowledge: Optional[SidebarKnowledge] = None
    attached_sources: list[AttachedTrainingSource] = Field(default_factory=list)


class GapTrainingService:
    """Bootstraps a focused training session to resolve a single active
    knowledge gap (any category except those with
    ``resolution_type='config_change'``).
    """

    def __init__(self, db_session: AsyncSession):
        self.db = db_session
        self.onboarding_repo = OnboardingRepository(db_session)

    async def start_training_session_for_gap(
        self,
        *,
        organization_id: str,
        summary_id: str,
        user_id,
        knowledge_asset_ids: Optional[list[_UUID]] = None,
        training_sources: Optional[list[dict[str, Any]]] = None,
    ) -> StartTrainingSessionResponse:
        """
        Validate the gap, find the org's primary interviewer, build a focused
        rubric containing just the gap's question, persist the gap linkage on
        the new session row, and start the interview engine.

        Raises:
            LookupError: gap not found in this organization (router → 404).
            ValueError: gap fails eligibility checks, no primary interviewer
                configured, or interviewer not ready (router → 422).
        """
        # Defensive UUID cast — ``current_user.id`` may arrive as a string in
        # some auth paths. Mirrors the isinstance pattern used elsewhere
        # (e.g. knowledge_gap_service.mark_resolved_by_prompt_version).
        user_uuid = (
            user_id if isinstance(user_id, _UUID) else _UUID(str(user_id))
        )
        org_uuid = _UUID(organization_id)
        source_refs = list(training_sources or [])
        if knowledge_asset_ids and source_refs:
            raise ValueError("Use either knowledge_asset_ids or training_sources, not both")
        if not source_refs:
            source_refs = [
                {"source_type": "knowledge_asset", "id": asset_id}
                for asset_id in (knowledge_asset_ids or [])
            ]
        if len(source_refs) > 1:
            raise ValueError("Only one source can be attached to a training session")

        requested_asset_ids: list[_UUID] = []
        requested_segment_ids: list[str] = []
        for source in source_refs:
            source_type = str(source.get("source_type") or "").strip()
            try:
                source_id = _UUID(str(source.get("id")))
            except (TypeError, ValueError):
                raise ValueError("Invalid training source id")
            if source_type == "knowledge_asset":
                requested_asset_ids.append(source_id)
            elif source_type == "video_segment":
                requested_segment_ids.append(str(source_id))
            else:
                raise ValueError(f"Unsupported training source type: {source_type}")

        # 1. Load + validate gap eligibility (defense-in-depth — the FE
        # dropdown gates on the same status + non-config_change predicates).
        # Lazy import: avoids a hard module-level cross-domain dep on the
        # evals package for callers that only import the response schema.
        from evals.knowledge_gap_service import KnowledgeGapService

        kg_service = KnowledgeGapService(self.db)
        summary = await kg_service.get_summary_by_id(organization_id, summary_id)
        if not summary:
            raise LookupError("Knowledge gap not found")
        if summary.status != "active":
            raise ValueError(f"Gap is not active (status={summary.status})")
        if summary.resolution_type == "config_change":
            raise ValueError(
                "Training-session resolution is not available for "
                "config_change gaps"
            )

        attached_assets = []
        attached_segments = []
        if requested_asset_ids:
            asset_repo = KnowledgeAssetRepository(self.db)
            attached_assets = await asset_repo.get_by_ids(
                requested_asset_ids,
                org_uuid,
            )
            found_ids = {asset.id for asset in attached_assets}
            missing_ids = [
                str(asset_id)
                for asset_id in requested_asset_ids
                if asset_id not in found_ids
            ]
            if missing_ids:
                raise ValueError(
                    "Knowledge asset not found for this organization: "
                    + ", ".join(missing_ids)
                )
            not_ready = [
                asset
                for asset in attached_assets
                if asset.processing_status != "completed"
            ]
            if not_ready:
                asset = not_ready[0]
                raise ValueError(
                    "Knowledge asset is not ready for training "
                    f"(status={asset.processing_status})"
                )
            video_assets = [
                asset for asset in attached_assets if asset.asset_type == "video"
            ]
            if video_assets:
                raise ValueError(
                    "Whole video assets cannot be attached to training sessions; "
                    "select a processed video segment instead"
                )
            empty_assets = [
                asset for asset in attached_assets if not _has_asset_context(asset)
            ]
            if empty_assets:
                raise ValueError(
                    "Knowledge asset does not have extracted context ready for training"
                )
        if requested_segment_ids:
            segment_repo = VideoSegmentRepository(self.db)
            segments_by_id = await segment_repo.get_by_segment_ids(
                requested_segment_ids
            )
            missing_ids = [
                segment_id
                for segment_id in requested_segment_ids
                if segment_id not in segments_by_id
            ]
            if missing_ids:
                raise ValueError(
                    "Video segment not found for this organization: "
                    + ", ".join(missing_ids)
                )
            attached_segments = [
                segments_by_id[segment_id] for segment_id in requested_segment_ids
            ]
            for segment in attached_segments:
                video = segment.organization_video
                if not video or video.organization_id != org_uuid:
                    raise ValueError(
                        "Video segment does not belong to this organization"
                    )
                if video.status != "ready":
                    raise ValueError(
                        "Video segment is not ready for training "
                        f"(video status={video.status})"
                    )
                if not _has_segment_context(segment):
                    raise ValueError(
                        "Video segment does not have usable transcript or "
                        "description context for training"
                    )

        # 2. Resolve org's primary interviewer.
        interviewer = await self.onboarding_repo.get_primary_interviewer_by_organization(
            org_uuid
        )
        if not interviewer:
            raise ValueError(
                "No primary training workspace configured for this organization"
            )
        if interviewer.processing_status != "completed":
            raise ValueError("Primary training workspace is not ready yet")

        # 3. Build focused rubric. Inline the gap context into the question
        # text — the helper grouping logic only reads question/title/topic_name
        # off each entry, so any context we want the interviewer LLM to see
        # has to live inside ``question``. unanswered_question keeps its
        # original phrasing byte-for-byte; other categories get a richer
        # block that includes the gap type and evidence snippets.
        if summary.category == "unanswered_question":
            focused_question_text = (
                f"{summary.topic}\n\n"
                f"Context from real conversations: {summary.summary}"
            )
        else:
            # get_raw_findings_for_summary returns (findings, session_map);
            # we only need the findings list. Evidence lives in
            # finding.finding_data["evidence"]/["details"]. Cap at 5 snippets,
            # trim each to 300 chars, to keep prompt size bounded.
            try:
                findings, _ = await kg_service.get_raw_findings_for_summary(
                    organization_id, summary_id
                )
            except Exception:
                # Evidence is best-effort: a failure here must not prevent
                # the session from starting. Fall back to no evidence block.
                logger.exception(
                    "Failed to fetch raw findings for gap %s; "
                    "continuing without evidence block",
                    summary_id,
                )
                findings = []
            evidence_lines: list[str] = []
            for f in findings[:5]:
                data = f.finding_data or {}
                evidence = (data.get("evidence") or "").strip()
                details = (data.get("details") or "").strip()
                snippet = evidence or details
                if snippet:
                    evidence_lines.append(f"- {snippet[:300]}")
            evidence_block = (
                "\n\nEvidence from real conversations:\n"
                + "\n".join(evidence_lines)
                if evidence_lines
                else ""
            )
            pretty_category = CATEGORY_LABELS.get(
                summary.category, summary.category
            )
            focused_question_text = (
                f"Knowledge gap: {summary.topic}\n"
                f"Type: {pretty_category}\n\n"
                f"Gap explanation: {summary.summary}"
                f"{evidence_block}\n\n"
                "Please share the information the agent needs to handle "
                "this in future conversations."
            )

        forced_question = {
            "question": focused_question_text,
            "topic_name": summary.topic,
        }
        rubric = build_focused_open_question_rubric(
            interviewer, forced_questions=[forced_question]
        )
        gap_training_context = _build_gap_training_source_context(
            assets=attached_assets,
            video_segments=attached_segments,
        )
        if gap_training_context:
            rubric["gap_training_context"] = gap_training_context

        # 4. Create session + persist gap linkage. Single commit so the
        # session row is atomic with its gap-resolution metadata.
        session = await self.onboarding_repo.create_session_for_interviewer(
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            interview_rubric=rubric,
            total_topics=rubric.get("total_topics", 0),
            interviewee_name=None,
            interviewee_email=None,
            ingestion_batch_id=(
                interviewer.knowledge_profile.last_ingestion_batch_id
                if interviewer.knowledge_profile else None
            ),
        )
        session.resolving_gap_summary_ids = [str(summary.id)]
        session.created_by_user_id = user_uuid
        await self.db.commit()

        # 5. Start engine. Mirror the existing fallback in
        # ``start_public_interview`` — engine errors should not orphan the
        # session, the user can still answer with the focused question text.
        engine = AdaptiveInterviewEngine(self.db)
        try:
            result = await engine.start_interview(session.id)
            first_question = result.get("opening_message") or focused_question_text
            suggested = result.get("suggested_answers", [])
            sel_type = result.get("suggestion_selection_type", "single")
        except Exception:
            logger.exception(
                "Engine failed to start session %s; using focused-question fallback",
                session.id,
            )
            first_question = focused_question_text
            suggested = []
            sel_type = "single"

        # 6. Compute initial topic confidence + sidebar — same shape the
        # public ``/start`` endpoint returns so the FE seed entry-point can
        # populate identical state without a second round-trip.
        updated = await self.onboarding_repo.get_session_by_id(session.id)
        topic_confidence = AdaptiveInterviewEngine.compute_topic_confidence(
            rubric, (updated.field_confidence or {}) if updated else {}
        )
        sidebar = build_sidebar_for_interviewer(interviewer, rubric)

        return StartTrainingSessionResponse(
            interviewer_token=interviewer.token,
            interviewer_name=interviewer.name,
            interviewer_description=interviewer.description,
            session_id=session.id,
            first_question=first_question,
            suggested_answers=suggested,
            suggestion_selection_type=sel_type,
            total_topics=rubric.get("total_topics", 0),
            current_topic_index=0,
            topics=extract_topic_summaries(rubric),
            topic_confidence=topic_confidence,
            sidebar_knowledge=SidebarKnowledge(**sidebar) if sidebar else None,
            attached_sources=_build_attached_source_response(gap_training_context),
        )
