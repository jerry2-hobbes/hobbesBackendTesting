"""
Canonical interviewer knowledge profile service.

This service keeps a single resolved knowledge state per interviewer and merges
completed interview sessions back into it so future sessions and downstream
generators do not rely only on the latest transcript.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from anthropic import AsyncAnthropic
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.interviewer_ingestion_batch_repository import (
    InterviewerIngestionBatchRepository,
)
from db.repositories.interviewer_knowledge_profile_repository import (
    InterviewerKnowledgeProfileRepository,
)
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.video_segment_repository import VideoSegmentRepository
from .interview_planner_service import (
    COMPANY_PROMPT_FIELD,
    TOOLS_POLICY_FIELD,
    INTERVIEW_TOPICS,
    InterviewPlannerService,
    normalize_prompt_confidence_fields,
)

logger = logging.getLogger(__name__)


class ConcurrentKnowledgeProfileUpdateError(RuntimeError):
    """Raised when a canonical knowledge profile changes during an in-flight merge."""

PROMPT_IMPACT_RULES: Dict[str, Dict[str, Any]] = {
    "product_overview": {
        "label": "Product Overview",
        "severity": "recommended",
        "prompt_fields": [COMPANY_PROMPT_FIELD, "features", "use_cases"],
    },
    "customer_questions": {
        "label": "Customer Questions",
        "severity": "recommended",
        "prompt_fields": [COMPANY_PROMPT_FIELD, "pricing_summary"],
    },
    "sales_process": {
        "label": "Sales Process",
        "severity": "required",
        "prompt_fields": [
            COMPANY_PROMPT_FIELD,
            TOOLS_POLICY_FIELD,
            "calendar_link",
        ],
    },
    "product_demos": {
        "label": "Product Demos",
        "severity": "recommended",
        "prompt_fields": [COMPANY_PROMPT_FIELD, TOOLS_POLICY_FIELD],
    },
    "ideal_customer": {
        "label": "Ideal Customer",
        "severity": "required",
        "prompt_fields": [COMPANY_PROMPT_FIELD, "icp_criteria"],
    },
    "objections": {
        "label": "Objection Handling",
        "severity": "required",
        "prompt_fields": [COMPANY_PROMPT_FIELD],
    },
    "technical": {
        "label": "Technical Details",
        "severity": "recommended",
        "prompt_fields": [COMPANY_PROMPT_FIELD, "privacy_compliance"],
    },
    "branding": {
        "label": "Branding & Messaging",
        "severity": "recommended",
        "prompt_fields": [COMPANY_PROMPT_FIELD],
    },
    "pricing": {
        "label": "Pricing",
        "severity": "required",
        "prompt_fields": [
            "pricing_summary",
            "pricing_disclosure_status",
            COMPANY_PROMPT_FIELD,
        ],
    },
}

PROMPT_IMPACT_SEVERITY_ORDER = {"none": 0, "recommended": 1, "required": 2}
KNOWLEDGE_MERGE_MODEL = os.getenv("KNOWLEDGE_MERGE_MODEL", os.getenv("INTERVIEW_MODEL", "claude-sonnet-4-6"))
TRANSCRIPT_TOPIC_SYNTHESIS_CHUNK_CHARS = 4000
KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS = float(
    os.getenv("KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS", "90")
)
TOPIC_SUMMARY_WARNING_CHARS = 1800
TOPIC_SUMMARY_MAX_CHARS = 2400
CUTOFF_LANGUAGE_RE = re.compile(
    r"\b(cut off|truncated|incomplete|missing context|not fully captured)\b",
    re.IGNORECASE,
)


class MergeTopicProposal(BaseModel):
    topic_id: str
    topic_name: Optional[str] = None
    summary: str
    confidence_level: float = 0.75
    resolved_open_question_keys: List[str] = Field(default_factory=list)
    field_confidence_updates: Dict[str, float] = Field(default_factory=dict)


class SessionMergeProposal(BaseModel):
    session_summary: Optional[str] = None
    confirmed_topics: List[MergeTopicProposal] = Field(default_factory=list)
    new_open_questions: List[Dict[str, Any]] = Field(default_factory=list)
    additional_field_confidence_updates: Dict[str, float] = Field(default_factory=dict)


class AdminResolutionMatchProposal(BaseModel):
    input_question_key: Optional[str] = None
    question_key: str
    topic_id: Optional[str] = None
    topic_name: Optional[str] = None
    resolution_summary: str
    field_confidence_updates: Dict[str, float] = Field(default_factory=dict)


class AdminResolutionProposal(BaseModel):
    matches: List[AdminResolutionMatchProposal] = Field(default_factory=list)


class KnowledgeProfileService:
    """Maintains canonical interviewer knowledge across uploads and sessions."""

    def __init__(self, db_session: AsyncSession):
        self.db_session = db_session
        self.onboarding_repository = OnboardingRepository(db_session)
        self.batch_repository = InterviewerIngestionBatchRepository(db_session)
        self.profile_repository = InterviewerKnowledgeProfileRepository(db_session)
        self.planner = InterviewPlannerService(db_session)
        api_key = os.getenv("ANTHROPIC_API_KEY")
        self.merge_client = AsyncAnthropic(api_key=api_key) if api_key else None

    async def seed_from_interviewer(
        self,
        interviewer_id: UUID,
        *,
        created_by_user_id: Optional[UUID] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
        trigger_type: str = "upload",
    ):
        """
        Ensure the interviewer has a canonical profile and ingestion batch.

        The initial profile is seeded from the current extracted facets, synthesis,
        and rubric produced during interviewer creation.
        """
        interviewer = await self.onboarding_repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        existing_profile = await self.profile_repository.get_by_interviewer_id(
            interviewer.id,
            for_update=True,
        )
        base_version = existing_profile.version if existing_profile else 0

        seed_state = await self._build_seed_state(
            interviewer,
            knowledge_asset_ids=knowledge_asset_ids or [],
        )
        open_questions = seed_state["open_questions"]
        conflicts = seed_state["conflicts"]
        batch = await self.batch_repository.create_batch(
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            created_by_user_id=created_by_user_id,
            trigger_type=trigger_type,
            status="completed",
            knowledge_asset_ids=knowledge_asset_ids or [],
            base_profile_version=base_version,
            draft_synthesis=interviewer.synthesis or {},
            draft_open_questions=open_questions,
            draft_conflicts=conflicts,
        )

        if existing_profile:
            previous_knowledge = dict(existing_profile.knowledge_profile or {})
            previous_open_questions = list(existing_profile.open_questions or [])
            source_map = self._merge_seed_source_map(
                existing_profile.source_map or {},
                seed_state["source_map"],
                knowledge_asset_ids or [],
            )
            next_knowledge = self._merge_seed_knowledge_profile(
                previous_knowledge,
                seed_state["knowledge_profile"],
            )
            next_confidence = self._merge_confidence(
                existing_profile.confidence_by_area or {},
                seed_state["initial_confidence"],
            )
            next_open_questions = self._merge_open_questions(existing_profile.open_questions, open_questions)
            material_change = self._has_material_profile_change(
                previous_knowledge,
                next_knowledge,
                previous_open_questions,
                next_open_questions,
            )
            next_version = base_version + 1 if material_change else base_version
            profile = await self.profile_repository.update_profile(
                existing_profile.id,
                expected_version=base_version,
                version=next_version,
                knowledge_profile=next_knowledge,
                confidence_by_area=next_confidence,
                last_ingestion_batch_id=batch.id,
                open_questions=next_open_questions,
                source_map=source_map,
            )
            if not profile:
                raise ConcurrentKnowledgeProfileUpdateError(
                    f"Canonical profile for interviewer {interviewer.id} changed during seed merge"
                )
            await self._record_prompt_impact(
                interviewer,
                profile=profile,
                previous_knowledge=previous_knowledge,
                previous_open_questions=previous_open_questions,
                ingestion_batch_id=batch.id,
                previous_profile_version=base_version,
            )
            return profile, batch

        profile = await self.profile_repository.create_profile(
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            knowledge_profile=seed_state["knowledge_profile"],
            confidence_by_area=seed_state["initial_confidence"],
            open_questions=open_questions,
            source_map=seed_state["source_map"],
            version=1,
            last_ingestion_batch_id=batch.id,
        )
        await self._record_prompt_impact(
            interviewer,
            profile=profile,
            previous_knowledge={},
            previous_open_questions=[],
            ingestion_batch_id=batch.id,
            previous_profile_version=0,
        )
        return profile, batch

    async def rebuild_profile_from_history(
        self,
        interviewer_id: UUID,
        *,
        created_by_user_id: Optional[UUID] = None,
        trigger_type: str = "reingest",
        replay_completed_sessions: bool = True,
    ):
        """
        Rebuild the canonical profile from the interviewer's current sources and,
        optionally, replay completed sessions in chronological order.
        """
        interviewer = await self.onboarding_repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        existing_profile = await self.profile_repository.get_by_interviewer_id(
            interviewer.id,
            for_update=True,
        )
        base_version = existing_profile.version if existing_profile else 0
        knowledge_asset_ids = [
            UUID(str(asset_id))
            for asset_id in (interviewer.knowledge_asset_ids or [])
        ]
        seed_state = await self._build_seed_state(
            interviewer,
            knowledge_asset_ids=knowledge_asset_ids,
        )

        batch = await self.batch_repository.create_batch(
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            created_by_user_id=created_by_user_id,
            trigger_type=trigger_type,
            status="processing" if replay_completed_sessions else "completed",
            knowledge_asset_ids=knowledge_asset_ids,
            base_profile_version=base_version,
            draft_synthesis=interviewer.synthesis or {},
            draft_open_questions=seed_state["open_questions"],
            draft_conflicts=seed_state["conflicts"],
        )

        if existing_profile:
            previous_knowledge = dict(existing_profile.knowledge_profile or {})
            previous_open_questions = list(existing_profile.open_questions or [])
            profile = await self.profile_repository.update_profile(
                existing_profile.id,
                expected_version=base_version,
                version=base_version + 1,
                knowledge_profile=seed_state["knowledge_profile"],
                confidence_by_area=seed_state["initial_confidence"],
                open_questions=seed_state["open_questions"],
                source_map=seed_state["source_map"],
                last_ingestion_batch_id=batch.id,
                last_merged_session_id=None,
            )
            if not profile:
                raise ConcurrentKnowledgeProfileUpdateError(
                    f"Canonical profile for interviewer {interviewer.id} changed during rebuild"
                )
        else:
            previous_knowledge = {}
            previous_open_questions = []
            profile = await self.profile_repository.create_profile(
                interviewer_id=interviewer.id,
                organization_id=interviewer.organization_id,
                knowledge_profile=seed_state["knowledge_profile"],
                confidence_by_area=seed_state["initial_confidence"],
                open_questions=seed_state["open_questions"],
                source_map=seed_state["source_map"],
                version=1,
                last_ingestion_batch_id=batch.id,
            )
        await self._record_prompt_impact(
            interviewer,
            profile=profile,
            previous_knowledge=previous_knowledge,
            previous_open_questions=previous_open_questions,
            ingestion_batch_id=batch.id,
            previous_profile_version=base_version,
        )

        if replay_completed_sessions:
            sessions = await self.onboarding_repository.get_sessions_by_interviewer(
                interviewer.id,
                limit=None,
            )
            completed_sessions = sorted(
                [session for session in sessions if session.phase == "completed"],
                key=lambda session: session.created_at,
            )
            for session in completed_sessions:
                hydrated_session = await self.onboarding_repository.get_session_by_id(
                    session.id,
                    include_entries=True,
                    include_interviewer=True,
                )
                if not hydrated_session:
                    continue
                patch = await self._build_profile_patch(
                    hydrated_session,
                    profile=profile,
                    merge_reason="reingest_replay",
                )
                profile = await self._apply_profile_patch(
                    profile,
                    interviewer,
                    proposed_patch=patch,
                    session_id=hydrated_session.id,
                    ingestion_batch_id=batch.id,
                    persist_session_updates=True,
                )

        final_status = "merged" if replay_completed_sessions else "completed"
        await self.batch_repository.update_batch(
            batch.id,
            status=final_status,
            merged_profile_version=profile.version,
        )
        return profile, batch

    async def simulate_profile_from_interviewer_snapshot(
        self,
        interviewer,
        *,
        replay_completed_sessions: bool = True,
        merge_reason: str = "preview",
    ):
        """Build an in-memory canonical profile from a hypothetical interviewer snapshot."""
        existing_profile = await self.profile_repository.get_by_interviewer_id(
            interviewer.id,
            for_update=False,
        )
        base_version = int(getattr(existing_profile, "version", 0) or 0)
        knowledge_asset_ids = [
            UUID(str(asset_id))
            for asset_id in (getattr(interviewer, "knowledge_asset_ids", None) or [])
        ]
        seed_state = await self._build_seed_state(
            interviewer,
            knowledge_asset_ids=knowledge_asset_ids,
        )
        profile = SimpleNamespace(
            id=getattr(existing_profile, "id", uuid4()),
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            version=(base_version + 1) if existing_profile else 1,
            knowledge_profile=seed_state["knowledge_profile"],
            confidence_by_area=seed_state["initial_confidence"],
            open_questions=seed_state["open_questions"],
            source_map=seed_state["source_map"],
            last_ingestion_batch_id=None,
            last_merged_session_id=None,
        )

        if replay_completed_sessions:
            sessions = await self.onboarding_repository.get_sessions_by_interviewer(
                interviewer.id,
                limit=None,
            )
            completed_sessions = sorted(
                [session for session in sessions if session.phase == "completed"],
                key=lambda session: session.created_at,
            )
            for session in completed_sessions:
                hydrated_session = await self.onboarding_repository.get_session_by_id(
                    session.id,
                    include_entries=True,
                    include_interviewer=True,
                )
                if not hydrated_session:
                    continue
                patch = await self._build_profile_patch(
                    hydrated_session,
                    profile=profile,
                    merge_reason=merge_reason,
                )
                profile = await self._apply_profile_patch_in_memory(
                    profile,
                    interviewer,
                    proposed_patch=patch,
                    session_id=hydrated_session.id,
                )

        return profile

    async def merge_session_into_profile(
        self,
        session_id: UUID,
        *,
        merge_reason: str,
    ):
        """
        Merge a completed session back into the canonical interviewer profile.
        """
        session = await self.onboarding_repository.get_session_by_id(
            session_id,
            include_entries=True,
            include_interviewer=True,
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")
        if not session.interviewer_id or not session.interviewer:
            logger.info("Session %s has no interviewer; skipping profile merge", session_id)
            return None

        interviewer = session.interviewer
        profile = await self.profile_repository.get_by_interviewer_id(
            interviewer.id,
            for_update=True,
        )
        if not profile:
            profile, _ = await self.seed_from_interviewer(
                interviewer.id,
                created_by_user_id=interviewer.created_by_user_id,
                knowledge_asset_ids=[
                    UUID(str(asset_id))
                    for asset_id in (interviewer.knowledge_asset_ids or [])
                ],
                trigger_type="backfill",
            )

        proposed_patch = await self._build_profile_patch(
            session,
            profile=profile,
            merge_reason=merge_reason,
        )
        return await self._apply_profile_patch(
            profile,
            interviewer,
            proposed_patch=proposed_patch,
            session_id=session.id,
            ingestion_batch_id=session.ingestion_batch_id,
            persist_session_updates=True,
        )

    async def merge_session_into_interviewer_profile(
        self,
        session_id: UUID,
        *,
        target_interviewer_id: UUID,
        merge_reason: str,
        ingestion_batch_id: Optional[UUID] = None,
        persist_session_updates: bool = False,
    ):
        """Merge a session from any interviewer into the target interviewer's canonical profile."""
        session = await self.onboarding_repository.get_session_by_id(
            session_id,
            include_entries=True,
            include_interviewer=True,
        )
        if not session:
            raise ValueError(f"Session {session_id} not found")

        target_interviewer = await self.onboarding_repository.get_interviewer_by_id(target_interviewer_id)
        if not target_interviewer:
            raise ValueError(f"Target interviewer {target_interviewer_id} not found")

        profile = await self.profile_repository.get_by_interviewer_id(
            target_interviewer.id,
            for_update=True,
        )
        if not profile:
            profile, _ = await self.seed_from_interviewer(
                target_interviewer.id,
                created_by_user_id=target_interviewer.created_by_user_id,
                knowledge_asset_ids=[
                    UUID(str(asset_id))
                    for asset_id in (target_interviewer.knowledge_asset_ids or [])
                ],
                trigger_type="backfill",
            )

        proposed_patch = await self._build_profile_patch(
            session,
            profile=profile,
            merge_reason=merge_reason,
        )
        return await self._apply_profile_patch(
            profile,
            target_interviewer,
            proposed_patch=proposed_patch,
            session_id=session.id,
            ingestion_batch_id=ingestion_batch_id,
            persist_session_updates=persist_session_updates,
        )

    async def resolve_open_questions(
        self,
        interviewer_id: UUID,
        *,
        created_by_user_id: Optional[UUID] = None,
        resolutions: List[Dict[str, Any]],
    ):
        """Resolve canonical open questions directly from an admin workflow."""
        interviewer = await self.onboarding_repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        profile = await self.profile_repository.get_by_interviewer_id(
            interviewer.id,
            for_update=True,
        )
        if not profile:
            profile, _ = await self.seed_from_interviewer(
                interviewer.id,
                created_by_user_id=created_by_user_id or interviewer.created_by_user_id,
                knowledge_asset_ids=[
                    UUID(str(asset_id))
                    for asset_id in (interviewer.knowledge_asset_ids or [])
                ],
                trigger_type="backfill",
            )

        valid_resolutions = [
            item
            for item in (resolutions or [])
            if isinstance(item, dict)
            and isinstance(item.get("question"), dict)
            and str(item.get("answer") or "").strip()
        ]
        if not valid_resolutions:
            raise ValueError("At least one answered open question is required")

        existing_open_questions = list(profile.open_questions or [])
        if not existing_open_questions:
            raise ValueError("This training session has no open questions to resolve")

        base_version = int(profile.version or 0)
        batch = await self.batch_repository.create_batch(
            interviewer_id=interviewer.id,
            organization_id=interviewer.organization_id,
            created_by_user_id=created_by_user_id,
            trigger_type="manual_resolution",
            status="completed",
            knowledge_asset_ids=[
                UUID(str(asset_id))
                for asset_id in (interviewer.knowledge_asset_ids or [])
            ],
            base_profile_version=base_version,
            draft_synthesis=interviewer.synthesis or {},
            draft_open_questions=existing_open_questions,
            draft_conflicts=[],
        )

        previous_knowledge = dict(profile.knowledge_profile or {})
        previous_open_questions = existing_open_questions
        confirmed_topic_summaries = dict(previous_knowledge.get("confirmed_topic_summaries") or {})
        admin_resolutions = list(previous_knowledge.get("admin_resolutions") or [])
        resolution_confidence_updates: Dict[str, float] = {}
        matched_keys = {
            self._open_question_key(item.get("question"))
            for item in valid_resolutions
        }
        llm_resolution_proposal = await self._propose_admin_resolution_matches_with_llm(
            existing_open_questions=existing_open_questions,
            resolutions=valid_resolutions,
        )
        llm_matches_by_input_key = {
            self._open_question_key(match.input_question_key): match
            for match in (llm_resolution_proposal.matches if llm_resolution_proposal else [])
            if match.input_question_key
        }
        llm_matches_by_question_key = {
            self._open_question_key(match.question_key): match
            for match in (llm_resolution_proposal.matches if llm_resolution_proposal else [])
            if match.question_key
        }
        matched_keys.update(llm_matches_by_question_key.keys())
        resolution_time = datetime.now(timezone.utc).isoformat()

        for item in valid_resolutions:
            question = item["question"]
            answer = str(item.get("answer") or "").strip()
            input_question_key = self._open_question_key(question)
            llm_match = llm_matches_by_input_key.get(input_question_key) or llm_matches_by_question_key.get(
                input_question_key
            )
            topic_id = (
                item.get("topic_id")
                or (llm_match.topic_id if llm_match else None)
                or question.get("topic_id")
                or "product_overview"
            )
            topic_name = (
                item.get("topic_name")
                or (llm_match.topic_name if llm_match else None)
                or question.get("topic_name")
                or self._topic_name_for_id(topic_id)
            )
            existing_summary = dict(confirmed_topic_summaries.get(topic_id) or {})
            merged_summary = (
                str(llm_match.resolution_summary or "").strip()
                if llm_match and str(llm_match.resolution_summary or "").strip()
                else self._merge_topic_resolution_summary(
                    existing_summary.get("edited_summary") or existing_summary.get("summary"),
                    question=question,
                    answer=answer,
                    topic_id=topic_id,
                )
            )
            confirmed_topic_summaries[topic_id] = {
                **existing_summary,
                "topic_id": topic_id,
                "topic_name": topic_name,
                "summary": merged_summary,
                "edited_summary": merged_summary,
                "confirmed": True,
                "confidence_level": max(
                    float(existing_summary.get("confidence_level") or 0.0),
                    0.95,
                ),
                "source": "admin_resolution",
                "updated_at": resolution_time,
            }
            admin_resolutions.append(
                {
                    "question": question,
                    "answer": answer,
                    "topic_id": topic_id,
                    "topic_name": topic_name,
                    "resolved_at": resolution_time,
                }
            )
            for key, value in self._build_admin_resolution_confidence(topic_id).items():
                resolution_confidence_updates[key] = max(
                    resolution_confidence_updates.get(key, 0.0),
                    value,
                )
            if llm_match:
                for key, value in (llm_match.field_confidence_updates or {}).items():
                    if isinstance(value, (int, float)):
                        resolution_confidence_updates[str(key)] = max(
                            resolution_confidence_updates.get(str(key), 0.0),
                            float(value),
                        )

        next_open_questions = [
            item
            for item in existing_open_questions
            if self._open_question_key(item) not in matched_keys
        ]
        if len(next_open_questions) == len(existing_open_questions):
            raise ValueError("None of the provided questions matched current open questions")

        next_knowledge = {
            **previous_knowledge,
            "resolved_facets": previous_knowledge.get("resolved_facets") or interviewer.facets or {},
            "synthesis": previous_knowledge.get("synthesis") or interviewer.synthesis or {},
            "demo_strategy": previous_knowledge.get("demo_strategy") or await self._build_demo_strategy(interviewer),
            "confirmed_topic_summaries": confirmed_topic_summaries,
            "admin_resolutions": admin_resolutions[-50:],
        }
        next_confidence = self._merge_confidence(
            profile.confidence_by_area or {},
            resolution_confidence_updates,
        )
        next_source_map = self._merge_admin_resolution_source_map(
            profile.source_map or {},
            valid_resolutions,
            resolved_at=resolution_time,
        )
        next_version = base_version + 1

        profile = await self.profile_repository.update_profile(
            profile.id,
            expected_version=base_version,
            version=next_version,
            knowledge_profile=next_knowledge,
            confidence_by_area=next_confidence,
            open_questions=next_open_questions,
            source_map=next_source_map,
            last_ingestion_batch_id=batch.id,
        )
        if not profile:
            raise ConcurrentKnowledgeProfileUpdateError(
                f"Canonical profile for interviewer {interviewer.id} changed during open-question resolution"
            )
        await self._record_prompt_impact(
            interviewer,
            profile=profile,
            previous_knowledge=previous_knowledge,
            previous_open_questions=previous_open_questions,
            ingestion_batch_id=batch.id,
            previous_profile_version=base_version,
        )

        await self.batch_repository.update_batch(
            batch.id,
            status="merged",
            merged_profile_version=next_version,
        )

        refreshed_rubric = self.planner.generate_rubric_from_facets(
            interviewer.facets or {},
            synthesis=interviewer.synthesis or {},
            demo_video_facets=(interviewer.facets or {}).get("demo_video_context"),
            existing_confidence=next_confidence,
            existing_open_questions=next_open_questions,
        )
        await self.onboarding_repository.update_interviewer(
            interviewer.id,
            interview_rubric=refreshed_rubric,
        )
        return profile, batch

    async def _build_profile_patch(
        self,
        session,
        *,
        profile,
        merge_reason: str,
    ) -> Dict[str, Any]:
        deterministic_patch = self._build_profile_patch_deterministic(
            session,
            merge_reason=merge_reason,
        )
        deterministic_patch = await self._synthesize_transcript_topics_with_llm(
            session=session,
            deterministic_patch=deterministic_patch,
        )
        llm_patch = await self._propose_session_merge_patch_with_llm(
            session=session,
            profile=profile,
            deterministic_patch=deterministic_patch,
        )
        patch = llm_patch or deterministic_patch
        return self._replace_repair_session_summary(patch)

    _SYNTHETIC_TOPIC_RE = re.compile(r"^open_question_\d+$")

    def _resolve_canonical_topic_id(self, synthetic_id: str, session) -> str:
        """Map a synthetic topic ID back to its canonical topic ID.

        Cross-references the session's ``interview_rubric.canonical_open_questions``
        to find the original ``topic_id`` for each synthetic topic.  Falls back to
        ``product_overview`` when no match is found (same as admin resolution path).
        """
        canonical_topic_ids = {
            str(topic.get("id"))
            for topic in INTERVIEW_TOPICS
            if topic.get("id")
        }
        # Already canonical
        if synthetic_id in canonical_topic_ids:
            return synthetic_id

        # Not a synthetic ID pattern we know about
        if not (self._SYNTHETIC_TOPIC_RE.match(synthetic_id) or synthetic_id == "general_followup"):
            return synthetic_id

        # Try to find the original topic_id from canonical_open_questions
        rubric = getattr(session, "interview_rubric", None) or {}
        canonical_open_questions = rubric.get("canonical_open_questions") or []
        rubric_topics = rubric.get("topics") or []

        # Build a map from synthetic topic_id -> list of questions in that topic
        topic_questions: Dict[str, List[str]] = {}
        for topic in rubric_topics:
            tid = str(topic.get("id") or "")
            if tid:
                topic_questions[tid] = [
                    str(q.get("question") or "").strip().lower()
                    for q in (topic.get("questions") or [])
                    if q.get("question")
                ]

        # Match questions from the synthetic topic back to canonical open questions
        synthetic_questions = set(topic_questions.get(synthetic_id) or [])
        if synthetic_questions:
            for oq in canonical_open_questions:
                if not isinstance(oq, dict):
                    continue
                oq_text = str(
                    oq.get("question") or oq.get("title") or oq.get("topic_name") or ""
                ).strip().lower()
                if oq_text and oq_text in synthetic_questions:
                    original_topic_id = str(oq.get("topic_id") or "").strip()
                    if original_topic_id:
                        return original_topic_id

        return "product_overview"

    def _build_profile_patch_deterministic(
        self,
        session,
        *,
        merge_reason: str,
    ) -> Dict[str, Any]:
        merged_at = datetime.now(timezone.utc).isoformat()
        confirmed_topic_summaries: Dict[str, Dict[str, Any]] = {}
        open_questions: List[Dict[str, Any]] = []

        confirmed_topic_summaries = self._build_transcript_topic_summaries(
            session,
            merged_at=merged_at,
        )

        for summary in session.review_summaries or []:
            topic_id = summary.get("topic_id")
            if not topic_id:
                continue

            # Remap synthetic topic IDs to canonical ones
            canonical_id = self._resolve_canonical_topic_id(topic_id, session)

            generated_text = summary.get("summary") or ""
            edited_text = summary.get("edited_summary") or ""
            summary_text = edited_text or generated_text
            has_transcript_evidence = canonical_id in confirmed_topic_summaries
            if "wasn't covered" in summary_text.lower() and not has_transcript_evidence:
                open_questions.append(
                    {
                        "topic_id": canonical_id,
                        "topic_name": self._topic_name_for_id(canonical_id),
                        "question": "This topic was not covered in the interview.",
                        "source": "review_summary",
                    }
                )
                continue

            if not summary_text:
                continue

            if edited_text:
                source = "human_edited_review_summary"
            elif has_transcript_evidence:
                # Generated review summaries are UI/advisory when raw transcript
                # evidence exists. They should not overwrite canonical training.
                continue
            else:
                source = "legacy_review_summary"

            existing = confirmed_topic_summaries.get(canonical_id)
            if existing:
                existing_text = existing.get("summary") or ""
                if source == "human_edited_review_summary":
                    existing["summary"] = summary_text
                    existing["source"] = source
                elif summary_text not in existing_text:
                    existing["summary"] = f"{existing_text}\n\n{summary_text}".strip()
                existing["confidence_level"] = max(
                    float(existing.get("confidence_level") or 0.0),
                    float(summary.get("confidence_level") or 0.0),
                )
            else:
                confirmed_topic_summaries[canonical_id] = {
                    "topic_name": self._topic_name_for_id(canonical_id),
                    "summary": summary_text,
                    "confirmed": bool(summary.get("confirmed", False)),
                    "confidence_level": summary.get("confidence_level"),
                    "source": source,
                    "session_id": str(session.id),
                    "updated_at": merged_at,
                }

        if not confirmed_topic_summaries:
            confirmed_topic_summaries = self._build_legacy_topic_summaries(
                session,
                merged_at=merged_at,
            )

        # Fold session-level sidebar corrections into confirmed topic summaries.
        # Corrections are stored as dot-paths ("section.field" -> value) and map
        # to topics via TOPIC_SYNTHESIS_SECTIONS. We append them as supplementary
        # context so the LLM merge step (if available) can incorporate them.
        session_corrections = getattr(session, "corrections", None) or {}
        if session_corrections:
            from .interview_planner_service import TOPIC_SYNTHESIS_SECTIONS
            # Build reverse map: synthesis section -> list of topic IDs
            section_to_topics: Dict[str, List[str]] = {}
            for tid, sections in TOPIC_SYNTHESIS_SECTIONS.items():
                for sec in sections:
                    section_to_topics.setdefault(sec, []).append(tid)

            for corr_path, corr_value in session_corrections.items():
                parts = corr_path.split(".", 1)
                if len(parts) != 2:
                    continue
                section_key, field_name = parts
                affected_topics = section_to_topics.get(section_key, [])
                for topic_id in affected_topics:
                    existing = confirmed_topic_summaries.get(topic_id)
                    correction_text = f"[Correction] {field_name}: {corr_value}"
                    if existing:
                        existing_summary = existing.get("summary", "")
                        existing["summary"] = f"{existing_summary}\n{correction_text}".strip()
                    else:
                        confirmed_topic_summaries[topic_id] = {
                            "topic_name": self._topic_name_for_id(topic_id),
                            "summary": correction_text,
                            "confirmed": True,
                            "confidence_level": 0.85,
                            "source": "sidebar_correction",
                            "session_id": str(session.id),
                            "updated_at": merged_at,
                        }

        gap_training_context = (
            (getattr(session, "interview_rubric", None) or {})
            .get("gap_training_context")
            or {}
        )
        gap_training_asset_ids = [
            str(asset_id)
            for asset_id in (gap_training_context.get("knowledge_asset_ids") or [])
            if asset_id
        ]
        gap_training_video_segment_ids = [
            str(segment_id)
            for segment_id in (gap_training_context.get("video_segment_ids") or [])
            if segment_id
        ]

        return {
            "merge_reason": merge_reason,
            "merged_at": merged_at,
            "session_id": str(session.id),
            "session_summary": session.summary,
            "confirmed_topic_summaries": confirmed_topic_summaries,
            "field_confidence": session.field_confidence or {},
            "open_questions": open_questions,
            "resolved_open_question_keys": [],
            "gap_training_knowledge_asset_ids": gap_training_asset_ids,
            "gap_training_video_segment_ids": gap_training_video_segment_ids,
        }

    def _replace_repair_session_summary(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        merge_reason = str(patch.get("merge_reason") or "")
        if not merge_reason.startswith("transcript_repair"):
            return patch

        repaired_summary = self._compose_repair_session_summary(
            patch.get("confirmed_topic_summaries") or {}
        )
        if not repaired_summary:
            return patch

        return {
            **patch,
            "session_summary": repaired_summary,
        }

    def _compose_repair_session_summary(
        self,
        confirmed_topic_summaries: Dict[str, Any],
    ) -> Optional[str]:
        topic_lines: List[str] = []
        for topic_id, payload in confirmed_topic_summaries.items():
            if not isinstance(payload, dict):
                continue
            source = str(payload.get("source") or "")
            if source not in {
                "transcript_topic_summary",
                "human_edited_review_summary",
                "legacy_review_summary",
            }:
                continue
            topic_name = str(payload.get("topic_name") or self._topic_name_for_id(str(topic_id)))
            summary = str(payload.get("summary") or "").strip()
            if not summary:
                continue
            topic_lines.append(f"{topic_name}: {self._first_sentence(summary)}")

        if not topic_lines:
            return None

        summary = (
            "Canonical training context was rebuilt from the raw interview transcript. "
            + " ".join(topic_lines)
        )
        return self._compact_sentence_summary(summary, max_chars=1600)

    def _first_sentence(self, text: str) -> str:
        normalized = re.sub(r"\s+", " ", text).strip()
        if not normalized:
            return ""
        match = re.search(r"(?<=[.!?])\s+", normalized)
        if match:
            return normalized[: match.start()].strip()
        return normalized[:240].rstrip()

    def _compact_sentence_summary(self, text: str, *, max_chars: int) -> str:
        if len(text) <= max_chars:
            return text
        truncated = text[:max_chars].rstrip()
        sentence_end = max(
            truncated.rfind("."),
            truncated.rfind("!"),
            truncated.rfind("?"),
        )
        if sentence_end > max_chars // 2:
            return truncated[: sentence_end + 1]
        return truncated.rstrip(" ,;:") + "."

    async def _synthesize_transcript_topics_with_llm(
        self,
        *,
        session,
        deterministic_patch: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Replace raw transcript-evidence topic text with synthesized summaries."""
        client = getattr(self, "merge_client", None)
        if not client:
            return deterministic_patch

        topic_transcripts = self._build_user_transcripts_by_topic(session)
        if not topic_transcripts:
            return deterministic_patch

        confirmed_topic_summaries = dict(
            deterministic_patch.get("confirmed_topic_summaries") or {}
        )
        for topic_id, summary in list(confirmed_topic_summaries.items()):
            if not isinstance(summary, dict):
                continue
            if summary.get("source") != "transcript_topic_summary":
                continue
            transcript = topic_transcripts.get(topic_id)
            if not transcript:
                continue
            synthesized = await self._synthesize_one_topic_transcript(
                topic_id=topic_id,
                topic_name=summary.get("topic_name") or self._topic_name_for_id(topic_id),
                transcript=transcript,
            )
            if synthesized:
                topic_name = summary.get("topic_name") or self._topic_name_for_id(topic_id)
                issues = self.validate_topic_summary_text(
                    topic_id=topic_id,
                    source="transcript_topic_summary",
                    summary=synthesized,
                )
                blocking = [issue for issue in issues if issue["severity"] == "error"]
                if blocking:
                    repaired = await self._repair_topic_summary_shape(
                        topic_id=topic_id,
                        topic_name=topic_name,
                        summary=synthesized,
                        issues=blocking,
                    )
                    if repaired:
                        repaired_issues = self.validate_topic_summary_text(
                            topic_id=topic_id,
                            source="transcript_topic_summary",
                            summary=repaired,
                        )
                        repaired_blocking = [
                            issue
                            for issue in repaired_issues
                            if issue["severity"] == "error"
                        ]
                        if not repaired_blocking:
                            synthesized = repaired
                            blocking = []
                        else:
                            blocking = repaired_blocking

                if blocking:
                    logger.warning(
                        "Rejected synthesized transcript summary for topic %s: %s",
                        topic_id,
                        "; ".join(issue["message"] for issue in blocking),
                    )
                    continue
                confirmed_topic_summaries[topic_id] = {
                    **summary,
                    "summary": synthesized,
                }

        return {
            **deterministic_patch,
            "confirmed_topic_summaries": confirmed_topic_summaries,
        }

    def validate_profile_patch_summaries(
        self,
        patch: Dict[str, Any],
    ) -> List[Dict[str, str]]:
        issues: List[Dict[str, str]] = []
        for topic_id, summary_payload in (
            (patch.get("confirmed_topic_summaries") or {}).items()
        ):
            if not isinstance(summary_payload, dict):
                continue
            issues.extend(
                self.validate_topic_summary_text(
                    topic_id=str(topic_id),
                    source=str(summary_payload.get("source") or ""),
                    summary=str(summary_payload.get("summary") or ""),
                )
            )
        return issues

    def validate_topic_summary_text(
        self,
        *,
        topic_id: str,
        source: str,
        summary: str,
    ) -> List[Dict[str, str]]:
        text = (summary or "").strip()
        issues: List[Dict[str, str]] = []
        if not text:
            return issues

        def add(severity: str, code: str, message: str) -> None:
            issues.append(
                {
                    "severity": severity,
                    "code": code,
                    "topic_id": topic_id,
                    "source": source,
                    "message": message,
                }
            )

        if text.startswith("Interview transcript evidence:"):
            add("error", "raw_transcript_evidence", "summary still uses raw transcript evidence format")

        if self._contains_markdown_table(text):
            add("error", "markdown_table", "summary contains a markdown table")

        if self._contains_markdown_structure(text):
            add("error", "markdown_structure", "summary uses markdown/list structure instead of concise narrative")

        if re.search(r"\bResponse\s+\d+\s*:", text):
            add("error", "response_by_response", "summary restates transcript response-by-response")

        if self._appears_cut_off(text):
            add("error", "mid_sentence", "summary appears to end mid-sentence or mid-table")

        if source == "transcript_topic_summary" and CUTOFF_LANGUAGE_RE.search(text):
            add("error", "false_incomplete_language", "summary contains cutoff/truncation language")

        if len(text) > TOPIC_SUMMARY_MAX_CHARS:
            add(
                "error",
                "too_long",
                f"summary is {len(text)} chars; max is {TOPIC_SUMMARY_MAX_CHARS}",
            )
        elif len(text) > TOPIC_SUMMARY_WARNING_CHARS:
            add(
                "warning",
                "long_summary",
                f"summary is {len(text)} chars; review before applying",
            )

        return issues

    def _contains_markdown_table(self, text: str) -> bool:
        lines = [line.strip() for line in text.splitlines()]
        for idx, line in enumerate(lines[:-1]):
            if not (line.startswith("|") and line.endswith("|")):
                continue
            next_line = lines[idx + 1]
            if re.match(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$", next_line):
                return True
        return False

    def _contains_markdown_structure(self, text: str) -> bool:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if any(line.startswith("#") for line in lines):
            return True
        if any(re.fullmatch(r"-{3,}", line) for line in lines):
            return True
        bullet_count = sum(
            1
            for line in lines
            if re.match(r"^([-*]|\d+\.)\s+\S+", line)
        )
        return bullet_count >= 2

    def _appears_cut_off(self, text: str) -> bool:
        stripped = text.rstrip()
        if not stripped:
            return False
        last_line = stripped.splitlines()[-1].strip()
        if last_line.startswith("|") or last_line.endswith("|"):
            return True
        return stripped[-1] not in ".!?)\"'"

    def _build_user_transcripts_by_topic(self, session) -> Dict[str, str]:
        grouped: Dict[str, List[str]] = {}
        for idx, entry in enumerate(getattr(session, "entries", None) or [], start=1):
            if (entry.speaker or "").strip().lower() != "user":
                continue
            content = (entry.content or "").strip()
            if not content or content.lower() == "[skip]":
                continue
            topic_id = self._resolve_canonical_topic_id(
                str(entry.topic_id or "session_overview"),
                session,
            )
            sequence_number = getattr(entry, "sequence_number", None) or idx
            grouped.setdefault(topic_id, []).append(
                f"Response {sequence_number}: {content}"
            )
        return {
            topic_id: "\n\n".join(lines)
            for topic_id, lines in grouped.items()
            if lines
        }

    async def _synthesize_one_topic_transcript(
        self,
        *,
        topic_id: str,
        topic_name: str,
        transcript: str,
    ) -> Optional[str]:
        chunks = self._chunk_text(transcript, TRANSCRIPT_TOPIC_SYNTHESIS_CHUNK_CHARS)
        if len(chunks) == 1:
            logger.info(
                "Synthesizing transcript topic %s (%s chars)",
                topic_id,
                len(transcript),
            )
            return await self._call_topic_synthesis_model(
                self._topic_synthesis_prompt(
                    topic_id=topic_id,
                    topic_name=topic_name,
                    transcript=chunks[0],
                ),
                max_tokens=800,
            )

        chunk_summaries: List[str] = []
        for index, chunk in enumerate(chunks, start=1):
            logger.info(
                "Synthesizing transcript topic %s chunk %s/%s (%s chars)",
                topic_id,
                index,
                len(chunks),
                len(chunk),
            )
            chunk_summary = await self._call_topic_synthesis_model(
                self._topic_synthesis_prompt(
                    topic_id=topic_id,
                    topic_name=topic_name,
                    transcript=chunk,
                    chunk_label=f"chunk {index} of {len(chunks)}",
                ),
                max_tokens=700,
            )
            if chunk_summary:
                chunk_summaries.append(chunk_summary)

        if not chunk_summaries:
            return None

        logger.info(
            "Combining transcript topic %s from %s chunk summaries",
            topic_id,
            len(chunk_summaries),
        )
        return await self._call_topic_synthesis_model(
            f"""You are combining chunk summaries into one canonical training topic summary for the backend training merge.

Topic: {topic_name} ({topic_id})

Chunk summaries:
{chr(10).join(f"- {item}" for item in chunk_summaries)}

Write one concise narrative summary in the same style as existing reviewed customer topic summaries. Use 1-3 short paragraphs and target 600-1200 characters, with an absolute maximum of 1800 characters. Preserve concrete instructions, pricing, policies, examples, numbers, customer-facing wording, and explicit do/don't guidance. Do not use markdown headings, bullets, tables, section dividers, or response-by-response restatement. Do not mention chunking, truncation, missing context, incomplete records, or that the conversation was cut off unless a speaker explicitly said that in the source material. Return only the summary text.""",
            max_tokens=800,
        )

    async def _repair_topic_summary_shape(
        self,
        *,
        topic_id: str,
        topic_name: str,
        summary: str,
        issues: List[Dict[str, str]],
    ) -> Optional[str]:
        issue_text = "; ".join(
            f"{issue.get('code')}: {issue.get('message')}"
            for issue in issues
        )
        logger.info(
            "Repairing synthesized transcript topic %s summary shape: %s",
            topic_id,
            issue_text,
        )
        return await self._call_topic_synthesis_model(
            f"""Rewrite this canonical training topic summary so it passes the backend summary validator.

Topic: {topic_name} ({topic_id})

Validation issues:
{issue_text}

Current summary:
{summary}

Return one concise narrative summary only. Requirements: 1-2 short paragraphs, 600-1400 characters, absolute maximum {TOPIC_SUMMARY_WARNING_CHARS} characters, no markdown headings, no bullets, no tables, no response-by-response structure, no mention of truncation/cutoff/incomplete records/missing context unless explicitly stated by a speaker, and end with a complete sentence. Preserve the concrete facts, numbers, policies, examples, and customer-facing guidance.""",
            max_tokens=650,
        )

    def _topic_synthesis_prompt(
        self,
        *,
        topic_id: str,
        topic_name: str,
        transcript: str,
        chunk_label: Optional[str] = None,
    ) -> str:
        label = f" ({chunk_label})" if chunk_label else ""
        return f"""You are synthesizing raw interview transcript evidence into a canonical training topic summary for the backend training merge.

Topic: {topic_name} ({topic_id}){label}

Raw user transcript evidence:
{transcript}

Write one concise narrative summary in the same style as existing reviewed customer topic summaries. Use 1-3 short paragraphs and target 600-1200 characters, with an absolute maximum of 1800 characters. Preserve concrete instructions, pricing, policies, examples, numbers, customer-facing wording, and explicit do/don't guidance. Do not use markdown headings, bullets, tables, section dividers, or response-by-response restatement. Do not mention truncation, missing context, incomplete records, or that the conversation was cut off unless a speaker explicitly said that in the source material. Return only the summary text."""

    async def _call_topic_synthesis_model(
        self,
        prompt: str,
        *,
        max_tokens: int,
    ) -> Optional[str]:
        client = getattr(self, "merge_client", None)
        if not client:
            return None
        try:
            response = await asyncio.wait_for(
                client.messages.create(
                    model=KNOWLEDGE_MERGE_MODEL,
                    max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                ),
                timeout=KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Topic transcript synthesis timed out after %.0fs",
                KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS,
            )
            return None
        except Exception as exc:
            logger.warning("Topic transcript synthesis failed: %s", exc)
            return None

        for block in response.content:
            if block.type == "text":
                text = block.text.strip()
                return text or None
        return None

    def _chunk_text(self, text: str, max_chars: int) -> List[str]:
        if len(text) <= max_chars:
            return [text]
        chunks: List[str] = []
        start = 0
        while start < len(text):
            end = min(start + max_chars, len(text))
            if end < len(text):
                boundary = text.rfind("\n\n", start, end)
                if boundary > start + max_chars // 2:
                    end = boundary
            chunks.append(text[start:end].strip())
            start = end
        return [chunk for chunk in chunks if chunk]

    async def _propose_session_merge_patch_with_llm(
        self,
        *,
        session,
        profile,
        deterministic_patch: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Use an LLM to propose a structured session merge patch."""
        client = getattr(self, "merge_client", None)
        if not client:
            return None

        transcript_lines: List[str] = []
        for entry in session.entries or []:
            speaker = (entry.speaker or "").strip().lower()
            content = (entry.content or "").strip()
            if not content:
                continue
            label = "Interviewer" if speaker == "interviewer" else "User"
            transcript_lines.append(f"{label}: {content}")

        transcript = "\n".join(transcript_lines)
        review_summaries = session.review_summaries or []
        current_profile = profile.knowledge_profile or {}
        current_open_questions = profile.open_questions or []

        if not transcript and not review_summaries:
            return None

        prompt = f"""You are reconciling a completed interview session into a canonical training knowledge profile.

Current canonical confirmed topic summaries:
{json.dumps((current_profile.get("confirmed_topic_summaries") or {}), ensure_ascii=True, default=str)[:12000]}

Current canonical open questions:
{json.dumps(current_open_questions, ensure_ascii=True, default=str)[:6000]}

Current deterministic session merge patch:
{json.dumps(deterministic_patch, ensure_ascii=True, default=str)[:12000]}

Session review summaries (display/advisory only; these may be incomplete generated UI artifacts):
{json.dumps(review_summaries, ensure_ascii=True, default=str)[:10000]}

Raw session transcript (authoritative evidence; grouped deterministic patch above was built from this transcript):
{self._compact_text(transcript, max_chars=20000)}

Return JSON only with this shape:
{{
  "session_summary": "optional concise session summary",
  "confirmed_topics": [
    {{
      "topic_id": "topic id",
      "topic_name": "topic label",
      "summary": "narrative summary to store canonically",
      "confidence_level": 0.0,
      "resolved_open_question_keys": ["normalized open question keys resolved by this topic"],
      "field_confidence_updates": {{"optional_field": 0.0}}
    }}
  ],
  "new_open_questions": [
    {{"topic_id": "optional", "topic_name": "optional", "question": "new unresolved question", "source": "session_merge_llm"}}
  ],
  "additional_field_confidence_updates": {{"optional_field": 0.0}}
}}

IMPORTANT: For topic_id values, you MUST use only canonical topic IDs from this list:
{', '.join(str(t['id']) for t in INTERVIEW_TOPICS if t.get('id'))}.
Do NOT use synthetic IDs like "open_question_0", "open_question_1", "general_followup", or "Follow-up N".
If a session topic uses a synthetic ID, map it back to the most appropriate canonical topic from the list above.

        Only include information clearly supported by the raw transcript or explicit human edits. Treat generated review summaries as lower-authority hints and do not copy claims that the conversation was cut off/truncated/incomplete unless the raw transcript itself supports that. Resolve open questions semantically when the answer is clearly present. Omit unresolved or weak claims."""

        try:
            response = await asyncio.wait_for(
                client.messages.create(
                    model=KNOWLEDGE_MERGE_MODEL,
                    max_tokens=3000,
                    messages=[{"role": "user", "content": prompt}],
                ),
                timeout=KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS,
            )
            text = ""
            for block in response.content:
                if block.type == "text":
                    text = block.text
                    break
            if not text:
                return None
            payload = self._parse_json_response(text)
            if not isinstance(payload, dict):
                return None
            proposal = SessionMergeProposal.model_validate(payload)
        except asyncio.TimeoutError:
            logger.warning(
                "LLM session merge proposal timed out for session %s after %.0fs",
                session.id,
                KNOWLEDGE_MERGE_LLM_TIMEOUT_SECONDS,
            )
            return None
        except (ValidationError, Exception) as exc:
            logger.warning("LLM session merge proposal failed for session %s: %s", session.id, exc)
            return None

        confirmed_topic_summaries = dict(deterministic_patch.get("confirmed_topic_summaries") or {})
        resolved_keys: List[str] = []
        additional_confidence = dict(deterministic_patch.get("field_confidence") or {})
        llm_topic_ids: set[str] = set()
        for topic in proposal.confirmed_topics:
            # Normalize LLM-returned topic IDs to canonical ones
            resolved_topic_id = self._resolve_canonical_topic_id(topic.topic_id, session)
            topic_name = topic.topic_name or self._topic_name_for_id(resolved_topic_id)
            new_summary = topic.summary
            new_confidence = float(max(0.0, min(topic.confidence_level, 1.0)))
            issues = self.validate_topic_summary_text(
                topic_id=resolved_topic_id,
                source="transcript_topic_summary",
                summary=new_summary,
            )
            blocking = [issue for issue in issues if issue["severity"] == "error"]
            if blocking:
                logger.warning(
                    "Rejected LLM merge topic summary for topic %s: %s",
                    resolved_topic_id,
                    "; ".join(issue["message"] for issue in blocking),
                )
                continue

            existing = confirmed_topic_summaries.get(resolved_topic_id)
            if existing:
                existing_source = existing.get("source")
                # Human edits are explicit overrides. Keep them authoritative even
                # when the merge LLM proposes a transcript-derived summary.
                if existing_source == "human_edited_review_summary":
                    existing["confidence_level"] = max(
                        new_confidence,
                        float(existing.get("confidence_level") or 0.0),
                    )
                    resolved_keys.extend(topic.resolved_open_question_keys)
                    continue

                # The deterministic patch carries raw transcript evidence so the
                # LLM can reason from it, but canonical storage should keep the
                # LLM's synthesized topic summary. Only concatenate if multiple
                # LLM proposals collapse into the same canonical topic.
                if resolved_topic_id in llm_topic_ids:
                    existing_text = existing.get("summary") or ""
                    if new_summary and new_summary not in existing_text:
                        new_summary = f"{existing_text}\n\n{new_summary}"
                    else:
                        new_summary = existing_text
                new_confidence = max(new_confidence, float(existing.get("confidence_level") or 0.0))

            confirmed_topic_summaries[resolved_topic_id] = {
                "topic_name": topic_name,
                "summary": new_summary,
                "confirmed": True,
                "confidence_level": new_confidence,
                "source": "transcript_topic_summary",
                "session_id": str(session.id),
                "updated_at": deterministic_patch["merged_at"],
            }
            llm_topic_ids.add(resolved_topic_id)
            resolved_keys.extend(topic.resolved_open_question_keys)
            for key, value in (topic.field_confidence_updates or {}).items():
                if isinstance(value, (int, float)):
                    additional_confidence[str(key)] = max(additional_confidence.get(str(key), 0.0), float(value))

        for key, value in (proposal.additional_field_confidence_updates or {}).items():
            if isinstance(value, (int, float)):
                additional_confidence[str(key)] = max(additional_confidence.get(str(key), 0.0), float(value))

        # Normalize topic IDs in LLM-proposed open questions
        raw_open_questions = proposal.new_open_questions or deterministic_patch.get("open_questions") or []
        normalized_open_questions = []
        for oq in raw_open_questions:
            if isinstance(oq, dict) and oq.get("topic_id"):
                oq = dict(oq)
                oq["topic_id"] = self._resolve_canonical_topic_id(str(oq["topic_id"]), session)
            normalized_open_questions.append(oq)

        return {
            **deterministic_patch,
            "session_summary": proposal.session_summary or deterministic_patch.get("session_summary"),
            "confirmed_topic_summaries": confirmed_topic_summaries,
            "field_confidence": additional_confidence,
            "open_questions": normalized_open_questions,
            "resolved_open_question_keys": [
                key for key in {self._open_question_key(item) for item in resolved_keys if item}
                if key
            ],
        }

    async def _propose_admin_resolution_matches_with_llm(
        self,
        *,
        existing_open_questions: List[Dict[str, Any]],
        resolutions: List[Dict[str, Any]],
    ) -> Optional[AdminResolutionProposal]:
        client = getattr(self, "merge_client", None)
        if not client:
            return None

        normalized_open_questions = [
            {
                "question_key": self._open_question_key(question),
                "question": self._render_open_question(question),
                "topic_id": question.get("topic_id"),
                "topic_name": question.get("topic_name"),
                "source": question.get("source"),
            }
            for question in (existing_open_questions or [])
            if isinstance(question, dict)
        ]
        normalized_resolutions = [
            {
                "input_question_key": self._open_question_key(item.get("question")),
                "question": self._render_open_question(item.get("question") or {}),
                "answer": str(item.get("answer") or "").strip(),
                "topic_id": item.get("topic_id"),
                "topic_name": item.get("topic_name"),
            }
            for item in (resolutions or [])
            if isinstance(item, dict)
            and isinstance(item.get("question"), dict)
            and str(item.get("answer") or "").strip()
        ]
        if not normalized_open_questions or not normalized_resolutions:
            return None

        prompt = f"""You are matching admin-provided answers to canonical open questions for a training workspace.

Existing canonical open questions:
{json.dumps(normalized_open_questions, ensure_ascii=True, default=str)[:12000]}

Admin-provided answers:
{json.dumps(normalized_resolutions, ensure_ascii=True, default=str)[:12000]}

Return JSON only with this shape:
{{
  "matches": [
    {{
      "input_question_key": "key from the admin-provided answer",
      "question_key": "matched key from an existing canonical open question",
      "topic_id": "optional canonical topic id",
      "topic_name": "optional topic label",
      "resolution_summary": "narrative summary to store canonically",
      "field_confidence_updates": {{"optional_field": 0.0}}
    }}
  ]
}}

Only include matches where the answer clearly resolves the open question. Match semantically, not just by exact wording."""

        try:
            response = await client.messages.create(
                model=KNOWLEDGE_MERGE_MODEL,
                max_tokens=2000,
                messages=[{"role": "user", "content": prompt}],
            )
            text = ""
            for block in response.content:
                if block.type == "text":
                    text = block.text
                    break
            if not text:
                return None
            payload = self._parse_json_response(text)
            if not isinstance(payload, dict):
                return None
            return AdminResolutionProposal.model_validate(payload)
        except (ValidationError, Exception) as exc:
            logger.warning("LLM admin resolution proposal failed: %s", exc)
            return None

    def _parse_json_response(self, text: str) -> Any:
        """Best-effort JSON extraction for LLM responses."""
        raw = (text or "").strip()
        if not raw:
            return None
        if raw.startswith("```"):
            lines = raw.splitlines()
            if len(lines) >= 3:
                raw = "\n".join(lines[1:-1]).strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            start = raw.find("{")
            end = raw.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(raw[start:end + 1])
                except json.JSONDecodeError:
                    return None
            return None

    def _topic_name_for_id(self, topic_id: Optional[str]) -> str:
        topic_lookup = {
            str(topic.get("id")): str(topic.get("name") or topic.get("id"))
            for topic in INTERVIEW_TOPICS
            if topic.get("id")
        }
        normalized_topic_id = str(topic_id or "").strip()
        return topic_lookup.get(
            normalized_topic_id,
            normalized_topic_id.replace("_", " ").title() if normalized_topic_id else "Resolved Question",
        )

    def _open_question_key(self, question: Any) -> str:
        if not isinstance(question, dict):
            return str(question or "").strip().lower()
        text = " ".join(
            str(question.get(key) or "")
            for key in ("question", "title", "topic_name", "topic", "source")
        )
        return " ".join(text.lower().split())

    def _merge_topic_resolution_summary(
        self,
        existing_summary: Optional[str],
        *,
        question: Dict[str, Any],
        answer: str,
        topic_id: str,
    ) -> str:
        resolution_text = self._format_admin_resolution_statement(
            question=question,
            answer=answer,
            topic_id=topic_id,
        )
        existing = str(existing_summary or "").strip()
        if not existing:
            return resolution_text
        if resolution_text in existing:
            return existing
        return f"{existing}\n\n{resolution_text}"

    def _render_open_question(self, question: Dict[str, Any]) -> str:
        return (
            str(question.get("question") or "")
            or str(question.get("title") or "")
            or str(question.get("topic_name") or "")
            or str(question)
        ).strip()

    def _format_admin_resolution_statement(
        self,
        *,
        question: Dict[str, Any],
        answer: str,
        topic_id: str,
    ) -> str:
        normalized_answer = " ".join(str(answer or "").strip().split())
        if not normalized_answer:
            return ""

        if not normalized_answer.endswith((".", "!", "?")):
            normalized_answer = f"{normalized_answer}."

        topic_prefix = {
            "technical": "Technical details include",
            "sales_process": "Sales process guidance includes",
            "objections": "Objection handling guidance includes",
            "product_overview": "Additional product context includes",
            "customer_questions": "Customer-facing guidance includes",
            "branding": "Branding guidance includes",
            "ideal_customer": "Ideal customer guidance includes",
            "product_demos": "Demo guidance includes",
            "pricing": "Pricing guidance includes",
        }.get(str(topic_id or "").strip(), "Additional confirmed context includes")
        return f"{topic_prefix} {self._lowercase_first(normalized_answer)}"

    def _lowercase_first(self, text: str) -> str:
        value = str(text or "").strip()
        if not value:
            return value
        return value[:1].lower() + value[1:]

    def _build_admin_resolution_confidence(
        self,
        topic_id: str,
    ) -> Dict[str, float]:
        confidence_updates: Dict[str, float] = {}
        normalized_topic_id = str(topic_id or "").strip()
        if not normalized_topic_id:
            return confidence_updates

        confidence_updates[normalized_topic_id] = 0.95
        for topic in INTERVIEW_TOPICS:
            if str(topic.get("id")) != normalized_topic_id:
                continue
            for field in topic.get("target_fields") or []:
                confidence_updates[str(field)] = 0.8
            break
        return confidence_updates

    def _merge_admin_resolution_source_map(
        self,
        existing_source_map: Dict[str, Any],
        resolutions: List[Dict[str, Any]],
        *,
        resolved_at: str,
    ) -> Dict[str, Any]:
        source_map = dict(existing_source_map or {})
        admin_entries = list(source_map.get("admin_resolutions") or [])
        for item in resolutions:
            question = item.get("question") if isinstance(item, dict) else None
            answer = str((item or {}).get("answer") or "").strip()
            if not isinstance(question, dict) or not answer:
                continue
            admin_entries.append(
                {
                    "question": question,
                    "answer": answer,
                    "topic_id": item.get("topic_id") or question.get("topic_id") or "product_overview",
                    "resolved_at": resolved_at,
                }
            )
        source_map["admin_resolutions"] = admin_entries[-50:]
        return source_map

    def _merge_seed_knowledge_profile(
        self,
        existing_knowledge: Dict[str, Any],
        seed_knowledge: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Refresh doc-derived knowledge while preserving confirmed human inputs."""
        merged = dict(existing_knowledge or {})
        merged["resolved_facets"] = seed_knowledge.get("resolved_facets") or {}
        merged["synthesis"] = seed_knowledge.get("synthesis") or {}
        merged["demo_strategy"] = seed_knowledge.get("demo_strategy") or {}
        merged["confirmed_topic_summaries"] = dict(existing_knowledge.get("confirmed_topic_summaries") or {})
        merged["session_summaries"] = list(existing_knowledge.get("session_summaries") or [])
        return merged

    def _merge_seed_source_map(
        self,
        existing_source_map: Dict[str, Any],
        seed_source_map: Dict[str, Any],
        knowledge_asset_ids: List[UUID],
    ) -> Dict[str, Any]:
        source_map = dict(existing_source_map or {})
        assets = list(source_map.get("assets") or [])
        for asset_id in knowledge_asset_ids or []:
            asset_str = str(asset_id)
            if asset_str not in assets:
                assets.append(asset_str)
        source_map["assets"] = assets
        source_map["videos"] = seed_source_map.get("videos", [])
        source_map["seeded_from_interviewer_at"] = seed_source_map.get("seeded_from_interviewer_at")
        return source_map

    def _build_transcript_topic_summaries(
        self,
        session,
        *,
        merged_at: str,
    ) -> Dict[str, Dict[str, Any]]:
        """Build canonical training summaries from raw user transcript entries."""
        topic_names = {
            str(topic.get("id")): topic.get("name") or str(topic.get("id"))
            for topic in (((getattr(session, "interview_rubric", None) or {}).get("topics")) or [])
            if topic.get("id")
        }
        grouped: Dict[str, Dict[str, List[str]]] = {}

        for entry in getattr(session, "entries", None) or []:
            if (entry.speaker or "").strip().lower() != "user":
                continue
            raw_content = (entry.content or "").strip()
            if not raw_content or raw_content.lower() == "[skip]":
                continue

            canonical_id = self._resolve_canonical_topic_id(
                str(entry.topic_id or "session_overview"),
                session,
            )
            bucket = grouped.setdefault(canonical_id, {"insights": [], "responses": []})

            insights = entry.extracted_insights
            if isinstance(insights, dict):
                for key, value in insights.items():
                    if value in (None, "", [], {}):
                        continue
                    bucket["insights"].append(f"{key}: {value}")
            elif isinstance(insights, list):
                for value in insights:
                    if value not in (None, "", [], {}):
                        bucket["insights"].append(str(value))

            bucket["responses"].append(raw_content)

        summaries: Dict[str, Dict[str, Any]] = {}
        for topic_id, payload in grouped.items():
            parts: List[str] = []
            if payload["insights"]:
                parts.append("Key points: " + "; ".join(payload["insights"][:12]))
            if payload["responses"]:
                response_lines = [
                    f"Response {idx}: {text}"
                    for idx, text in enumerate(payload["responses"], start=1)
                ]
                parts.append("Interview transcript evidence:\n" + "\n\n".join(response_lines))

            summary_text = "\n\n".join(part.strip() for part in parts if part).strip()
            if not summary_text:
                continue

            summaries[topic_id] = {
                "topic_name": topic_names.get(topic_id) or self._topic_name_for_id(topic_id),
                "summary": self._compact_text(summary_text, max_chars=12000),
                "confirmed": True,
                "confidence_level": self._topic_confidence_from_fields(topic_id, session),
                "source": "transcript_topic_summary",
                "session_id": str(session.id),
                "updated_at": merged_at,
            }

        return summaries

    def _build_legacy_topic_summaries(
        self,
        session,
        *,
        merged_at: str,
    ) -> Dict[str, Dict[str, Any]]:
        """Recover topic summaries from older sessions without review summaries."""
        topic_names = {
            str(topic.get("id")): topic.get("name") or str(topic.get("id"))
            for topic in ((session.interview_rubric or {}).get("topics") or [])
            if topic.get("id")
        }
        grouped: Dict[str, Dict[str, List[str]]] = {}

        for entry in session.entries or []:
            if (entry.speaker or "").strip().lower() != "user":
                continue
            topic_id = str(entry.topic_id or "session_overview")
            bucket = grouped.setdefault(topic_id, {"insights": [], "responses": []})

            insights = entry.extracted_insights
            if isinstance(insights, dict):
                for key, value in insights.items():
                    if value in (None, "", [], {}):
                        continue
                    bucket["insights"].append(f"{key}: {value}")
            elif isinstance(insights, list):
                for value in insights:
                    if value not in (None, "", [], {}):
                        bucket["insights"].append(str(value))

            content = (entry.content or "").strip()
            if content:
                bucket["responses"].append(content)

        legacy_summaries: Dict[str, Dict[str, Any]] = {}
        for topic_id, payload in grouped.items():
            parts: List[str] = []
            if payload["insights"]:
                parts.append("Key points: " + "; ".join(payload["insights"][:6]))
            if payload["responses"]:
                parts.append("Interview responses: " + " ".join(payload["responses"][:3]))

            summary_text = " ".join(part.strip() for part in parts if part).strip()
            if not summary_text:
                continue

            legacy_summaries[topic_id] = {
                "topic_name": topic_names.get(topic_id, topic_id.replace("_", " ").title()),
                "summary": summary_text[:1500],
                "confirmed": True,
                "confidence_level": 0.7,
                "source": "legacy_entries",
                "session_id": str(session.id),
                "updated_at": merged_at,
            }

        return legacy_summaries

    def _compact_text(self, text: str, *, max_chars: int) -> str:
        if len(text) <= max_chars:
            return text
        head_chars = max_chars // 2
        tail_chars = max_chars - head_chars - 80
        return (
            text[:head_chars].rstrip()
            + "\n\n[Middle omitted from canonical summary; full transcript remains stored on the session.]\n\n"
            + text[-tail_chars:].lstrip()
        )

    def _topic_confidence_from_fields(self, topic_id: str, session) -> float:
        field_confidence = getattr(session, "field_confidence", None) or {}
        if not isinstance(field_confidence, dict):
            return 0.7
        topics = ((getattr(session, "interview_rubric", None) or {}).get("topics") or [])
        for topic in topics:
            if str(topic.get("id") or "") != topic_id:
                continue
            fields = topic.get("target_fields") or []
            scores = [
                float(field_confidence.get(field, 0.0))
                for field in fields
                if isinstance(field_confidence.get(field), (int, float))
            ]
            if scores:
                return sum(scores) / len(scores)
        return 0.7

    def _merge_confidence(
        self,
        existing: Dict[str, Any],
        incoming: Dict[str, Any],
    ) -> Dict[str, float]:
        merged = normalize_prompt_confidence_fields(existing)
        incoming_normalized = normalize_prompt_confidence_fields(incoming)
        for key, value in incoming_normalized.items():
            if not isinstance(value, (int, float)):
                continue
            merged[str(key)] = max(merged.get(str(key), 0.0), float(value))
        return self._augment_confidence_with_topics(merged)

    def _has_material_profile_change(
        self,
        previous_knowledge: Dict[str, Any],
        next_knowledge: Dict[str, Any],
        previous_open_questions: List[Dict[str, Any]],
        next_open_questions: List[Dict[str, Any]],
    ) -> bool:
        return (
            self._stable_json(previous_knowledge) != self._stable_json(next_knowledge)
            or self._stable_json(previous_open_questions) != self._stable_json(next_open_questions)
        )

    def _stable_json(self, value: Any) -> str:
        normalized = {} if value is None else value
        return json.dumps(normalized, sort_keys=True, ensure_ascii=True, default=str)

    def _augment_confidence_with_topics(
        self,
        field_confidence: Dict[str, float],
    ) -> Dict[str, float]:
        """Augment field-level confidence with topic/domain-level rollups."""
        augmented = dict(field_confidence or {})
        for topic in INTERVIEW_TOPICS:
            fields = topic.get("target_fields") or []
            if not fields:
                continue
            scores = [
                float(field_confidence.get(field, 0.0))
                for field in fields
                if isinstance(field_confidence.get(field), (int, float))
            ]
            if not scores:
                continue
            augmented[str(topic["id"])] = max(
                float(augmented.get(str(topic["id"]), 0.0)),
                sum(scores) / len(scores),
            )
        return augmented

    def _merge_source_map(
        self,
        existing: Dict[str, Any],
        *,
        proposed_patch: Dict[str, Any],
        session_id: UUID,
    ) -> Dict[str, Any]:
        merged = dict(existing or {})
        sessions = dict(merged.get("sessions") or {})
        sessions[str(session_id)] = {
            "merged_at": proposed_patch.get("merged_at"),
            "merge_reason": proposed_patch.get("merge_reason"),
            "topic_ids": sorted((proposed_patch.get("confirmed_topic_summaries") or {}).keys()),
        }
        merged["sessions"] = sessions
        attached_asset_ids = [
            str(asset_id)
            for asset_id in (proposed_patch.get("gap_training_knowledge_asset_ids") or [])
            if asset_id
        ]
        if attached_asset_ids:
            assets = [str(asset_id) for asset_id in (merged.get("assets") or [])]
            for asset_id in attached_asset_ids:
                if asset_id not in assets:
                    assets.append(asset_id)
            merged["assets"] = assets
        attached_segment_ids = [
            str(segment_id)
            for segment_id in (proposed_patch.get("gap_training_video_segment_ids") or [])
            if segment_id
        ]
        if attached_segment_ids:
            video_segments = [
                str(segment_id) for segment_id in (merged.get("video_segments") or [])
            ]
            for segment_id in attached_segment_ids:
                if segment_id not in video_segments:
                    video_segments.append(segment_id)
            merged["video_segments"] = video_segments
        return merged

    async def _build_seed_state(
        self,
        interviewer,
        *,
        knowledge_asset_ids: List[UUID],
    ) -> Dict[str, Any]:
        open_questions, conflicts = self._extract_open_questions(interviewer.synthesis or {})
        return {
            "open_questions": open_questions,
            "conflicts": conflicts,
            "knowledge_profile": {
                "resolved_facets": interviewer.facets or {},
                "synthesis": interviewer.synthesis or {},
                "demo_strategy": await self._build_demo_strategy(interviewer),
                "confirmed_topic_summaries": {},
                "session_summaries": [],
            },
            "source_map": {
                "assets": [str(asset_id) for asset_id in knowledge_asset_ids],
                "videos": await self._build_video_source_map(interviewer),
                "seeded_from_interviewer_at": datetime.now(timezone.utc).isoformat(),
            },
            "initial_confidence": self._augment_confidence_with_topics(
                ((interviewer.interview_rubric or {}).get("initial_confidence")) or {}
            ),
        }

    async def _apply_profile_patch(
        self,
        profile,
        interviewer,
        *,
        proposed_patch: Dict[str, Any],
        session_id: UUID,
        ingestion_batch_id: Optional[UUID],
        persist_session_updates: bool,
    ):
        previous_knowledge = dict(profile.knowledge_profile or {})
        previous_open_questions = list(profile.open_questions or [])
        existing_knowledge = dict(profile.knowledge_profile or {})
        confirmed_topic_summaries = dict(existing_knowledge.get("confirmed_topic_summaries") or {})
        confirmed_topic_summaries.update(proposed_patch.get("confirmed_topic_summaries") or {})

        session_summaries = list(existing_knowledge.get("session_summaries") or [])
        session_summaries = [item for item in session_summaries if item.get("session_id") != str(session_id)]
        if proposed_patch.get("session_summary"):
            session_summaries.append(
                {
                    "session_id": str(session_id),
                    "summary": proposed_patch["session_summary"],
                    "merged_at": proposed_patch["merged_at"],
                }
            )

        merged_knowledge = {
            **existing_knowledge,
            "resolved_facets": existing_knowledge.get("resolved_facets")
            or interviewer.facets
            or {},
            "synthesis": existing_knowledge.get("synthesis") or interviewer.synthesis or {},
            "demo_strategy": existing_knowledge.get("demo_strategy")
            or await self._build_demo_strategy(interviewer),
            "confirmed_topic_summaries": confirmed_topic_summaries,
            "session_summaries": session_summaries[-10:],
        }

        merged_confidence = self._merge_confidence(
            profile.confidence_by_area or {},
            proposed_patch.get("field_confidence") or {},
        )
        merged_source_map = self._merge_source_map(
            profile.source_map or {},
            proposed_patch=proposed_patch,
            session_id=session_id,
        )
        open_questions = self._merge_open_questions(
            profile.open_questions or [],
            proposed_patch.get("open_questions") or [],
        )
        resolved_open_question_keys = {
            self._open_question_key(item)
            for item in (proposed_patch.get("resolved_open_question_keys") or [])
            if item
        }
        # Only remove open questions for topic IDs confirmed in THIS session's patch,
        # not all previously confirmed topics (which would cause collateral removal).
        patch_topic_ids = set((proposed_patch.get("confirmed_topic_summaries") or {}).keys())
        if patch_topic_ids:
            open_questions = [
                item
                for item in open_questions
                if not (
                    isinstance(item, dict)
                    and (
                        item.get("topic_id") in patch_topic_ids
                        or self._open_question_key(item) in resolved_open_question_keys
                    )
                )
            ]
        elif resolved_open_question_keys:
            open_questions = [
                item
                for item in open_questions
                if self._open_question_key(item) not in resolved_open_question_keys
            ]

        next_version = int(profile.version or 0) + 1
        profile = await self.profile_repository.update_profile(
            profile.id,
            expected_version=int(profile.version or 0),
            version=next_version,
            knowledge_profile=merged_knowledge,
            confidence_by_area=merged_confidence,
            open_questions=open_questions,
            source_map=merged_source_map,
            last_ingestion_batch_id=ingestion_batch_id,
            last_merged_session_id=session_id,
        )
        if not profile:
            raise ConcurrentKnowledgeProfileUpdateError(
                f"Canonical profile for interviewer {interviewer.id} changed during session merge"
            )
        await self._record_prompt_impact(
            interviewer,
            profile=profile,
            previous_knowledge=previous_knowledge,
            previous_open_questions=previous_open_questions,
            ingestion_batch_id=ingestion_batch_id,
            previous_profile_version=int(profile.version or 0) - 1,
        )

        if persist_session_updates:
            session_updates = {
                "proposed_profile_patch": proposed_patch,
                "merge_status": "merged",
            }
            if (
                str(proposed_patch.get("merge_reason") or "") == "transcript_repair"
                and proposed_patch.get("session_summary")
            ):
                session_updates["summary"] = proposed_patch["session_summary"]
            await self.onboarding_repository.update_session(
                session_id,
                **session_updates,
            )

        if ingestion_batch_id:
            await self.batch_repository.update_batch(
                ingestion_batch_id,
                status="merged",
                merged_profile_version=next_version,
            )

        refreshed_rubric = self.planner.generate_rubric_from_facets(
            interviewer.facets or {},
            synthesis=interviewer.synthesis or {},
            demo_video_facets=(interviewer.facets or {}).get("demo_video_context"),
            existing_confidence=merged_confidence,
            existing_open_questions=open_questions,
        )
        await self.onboarding_repository.update_interviewer(
            interviewer.id,
            interview_rubric=refreshed_rubric,
        )
        return profile

    async def _apply_profile_patch_in_memory(
        self,
        profile,
        interviewer,
        *,
        proposed_patch: Dict[str, Any],
        session_id: UUID,
    ):
        """Apply a session patch to an in-memory simulated canonical profile."""
        existing_knowledge = dict(profile.knowledge_profile or {})
        confirmed_topic_summaries = dict(existing_knowledge.get("confirmed_topic_summaries") or {})
        confirmed_topic_summaries.update(proposed_patch.get("confirmed_topic_summaries") or {})

        session_summaries = list(existing_knowledge.get("session_summaries") or [])
        session_summaries = [item for item in session_summaries if item.get("session_id") != str(session_id)]
        if proposed_patch.get("session_summary"):
            session_summaries.append(
                {
                    "session_id": str(session_id),
                    "summary": proposed_patch["session_summary"],
                    "merged_at": proposed_patch["merged_at"],
                }
            )

        merged_knowledge = {
            **existing_knowledge,
            "resolved_facets": existing_knowledge.get("resolved_facets")
            or interviewer.facets
            or {},
            "synthesis": existing_knowledge.get("synthesis") or interviewer.synthesis or {},
            "demo_strategy": existing_knowledge.get("demo_strategy")
            or await self._build_demo_strategy(interviewer),
            "confirmed_topic_summaries": confirmed_topic_summaries,
            "session_summaries": session_summaries[-10:],
        }

        merged_confidence = self._merge_confidence(
            profile.confidence_by_area or {},
            proposed_patch.get("field_confidence") or {},
        )
        merged_source_map = self._merge_source_map(
            profile.source_map or {},
            proposed_patch=proposed_patch,
            session_id=session_id,
        )
        open_questions = self._merge_open_questions(
            profile.open_questions or [],
            proposed_patch.get("open_questions") or [],
        )
        resolved_open_question_keys = {
            self._open_question_key(item)
            for item in (proposed_patch.get("resolved_open_question_keys") or [])
            if item
        }
        # Only remove open questions for topic IDs confirmed in THIS session's patch,
        # not all previously confirmed topics (which would cause collateral removal).
        patch_topic_ids = set((proposed_patch.get("confirmed_topic_summaries") or {}).keys())
        if patch_topic_ids:
            open_questions = [
                item
                for item in open_questions
                if not (
                    isinstance(item, dict)
                    and (
                        item.get("topic_id") in patch_topic_ids
                        or self._open_question_key(item) in resolved_open_question_keys
                    )
                )
            ]
        elif resolved_open_question_keys:
            open_questions = [
                item
                for item in open_questions
                if self._open_question_key(item) not in resolved_open_question_keys
            ]

        return SimpleNamespace(
            id=getattr(profile, "id", uuid4()),
            interviewer_id=profile.interviewer_id,
            organization_id=profile.organization_id,
            version=int(getattr(profile, "version", 0) or 0) + 1,
            knowledge_profile=merged_knowledge,
            confidence_by_area=merged_confidence,
            open_questions=open_questions,
            source_map=merged_source_map,
            last_ingestion_batch_id=getattr(profile, "last_ingestion_batch_id", None),
            last_merged_session_id=session_id,
        )

    async def _record_prompt_impact(
        self,
        interviewer,
        *,
        profile,
        previous_knowledge: Dict[str, Any],
        previous_open_questions: List[Dict[str, Any]],
        ingestion_batch_id: Optional[UUID],
        previous_profile_version: int,
    ) -> None:
        assessment = self._assess_prompt_impact(
            interviewer=interviewer,
            previous_knowledge=previous_knowledge,
            previous_open_questions=previous_open_questions,
            current_knowledge=profile.knowledge_profile or {},
            current_open_questions=profile.open_questions or [],
            current_profile_version=int(profile.version or 0),
        )
        canonical_diff = {
            "profile_version_before": previous_profile_version,
            "profile_version_after": int(profile.version or 0),
            "changed_domains": assessment["changed_domains"],
            "changed_domain_details": assessment["changed_domain_details"],
            "assessed_at": assessment["assessed_at"],
        }
        prompt_summary = {
            "status": assessment["status"],
            "impact_level": assessment["impact_level"],
            "summary": assessment["summary"],
            "domains": assessment["changed_domains"],
            "impacted_prompt_fields": assessment["impacted_prompt_fields"],
            "reasons": assessment["reasons"],
            "assessed_at": assessment["assessed_at"],
            "profile_version": assessment["current_profile_version"],
            "last_prompt_profile_version": assessment["last_prompt_profile_version"],
        }

        await self.onboarding_repository.update_interviewer(
            interviewer.id,
            prompt_status=assessment["status"],
            prompt_impact_summary=prompt_summary,
        )
        if ingestion_batch_id:
            await self.batch_repository.update_batch(
                ingestion_batch_id,
                merged_profile_version=int(profile.version or 0),
                canonical_diff=canonical_diff,
                prompt_impact=prompt_summary,
            )

    def _assess_prompt_impact(
        self,
        *,
        interviewer,
        previous_knowledge: Dict[str, Any],
        previous_open_questions: List[Dict[str, Any]],
        current_knowledge: Dict[str, Any],
        current_open_questions: List[Dict[str, Any]],
        current_profile_version: int,
    ) -> Dict[str, Any]:
        assessed_at = datetime.now(timezone.utc).isoformat()
        previous_domains = self._extract_prompt_domains(previous_knowledge, previous_open_questions)
        current_domains = self._extract_prompt_domains(current_knowledge, current_open_questions)
        changed_domain_details: List[Dict[str, Any]] = []
        impacted_prompt_fields: List[str] = []
        impact_level = "none"

        for domain, rule in PROMPT_IMPACT_RULES.items():
            previous_payload = previous_domains.get(domain)
            current_payload = current_domains.get(domain)
            if self._stable_json(previous_payload) == self._stable_json(current_payload):
                continue
            changed_domain_details.append(
                {
                    "domain": domain,
                    "label": rule["label"],
                    "severity": rule["severity"],
                    "prompt_fields": rule["prompt_fields"],
                }
            )
            impacted_prompt_fields.extend(rule["prompt_fields"])
            if PROMPT_IMPACT_SEVERITY_ORDER[rule["severity"]] > PROMPT_IMPACT_SEVERITY_ORDER[impact_level]:
                impact_level = rule["severity"]

        reasons = [
            f"{item['label']} changed"
            for item in changed_domain_details
        ]
        last_prompt_profile_version = getattr(interviewer, "last_prompt_profile_version", None)
        changed_domains = [item["domain"] for item in changed_domain_details]

        if current_profile_version and last_prompt_profile_version is None:
            impact_level = "required"
            if not reasons:
                reasons.append("No generated prompt is associated with the canonical knowledge yet.")

        if current_profile_version and last_prompt_profile_version is not None and last_prompt_profile_version < current_profile_version and not reasons:
            reasons.append("Canonical knowledge is newer than the last generated prompt.")
            impact_level = max(
                (impact_level, "recommended"),
                key=lambda item: PROMPT_IMPACT_SEVERITY_ORDER[item],
            )

        status = "up_to_date"
        if (
            last_prompt_profile_version is None
            or last_prompt_profile_version < current_profile_version
            or changed_domains
        ):
            status = "stale"

        summary = "Prompt is up to date with canonical knowledge."
        if status == "stale":
            if reasons:
                summary = "Prompt regeneration is recommended: " + "; ".join(reasons)
            else:
                summary = "Prompt regeneration is recommended because canonical knowledge changed."

        return {
            "status": status,
            "impact_level": impact_level,
            "summary": summary,
            "changed_domains": changed_domains,
            "changed_domain_details": changed_domain_details,
            "impacted_prompt_fields": sorted(set(impacted_prompt_fields)),
            "reasons": reasons,
            "assessed_at": assessed_at,
            "current_profile_version": current_profile_version,
            "last_prompt_profile_version": last_prompt_profile_version,
        }

    def _extract_prompt_domains(
        self,
        knowledge_profile: Dict[str, Any],
        open_questions: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        resolved_facets = (knowledge_profile or {}).get("resolved_facets") or {}
        confirmed = (knowledge_profile or {}).get("confirmed_topic_summaries") or {}
        return {
            "product_overview": {
                "product": resolved_facets.get("product"),
                "value_propositions": resolved_facets.get("value_propositions"),
                "topic_summary": confirmed.get("product_overview"),
            },
            "customer_questions": {
                "faq": resolved_facets.get("features"),
                "topic_summary": confirmed.get("customer_questions"),
                "open_questions": self._filter_open_questions(open_questions, domain="customer_questions"),
            },
            "sales_process": {
                "calls_to_action": resolved_facets.get("calls_to_action"),
                "use_cases": resolved_facets.get("use_cases"),
                "topic_summary": confirmed.get("sales_process"),
                "open_questions": self._filter_open_questions(open_questions, domain="sales_process"),
            },
            "product_demos": {
                "demo_strategy": (knowledge_profile or {}).get("demo_strategy"),
                "topic_summary": confirmed.get("product_demos"),
            },
            "ideal_customer": {
                "target_audience": resolved_facets.get("target_audience"),
                "topic_summary": confirmed.get("ideal_customer"),
                "open_questions": self._filter_open_questions(open_questions, domain="ideal_customer"),
            },
            "objections": {
                "objections": resolved_facets.get("objections"),
                "topic_summary": confirmed.get("objections"),
                "open_questions": self._filter_open_questions(open_questions, domain="objections"),
            },
            "technical": {
                "integrations": resolved_facets.get("integrations"),
                "topic_summary": confirmed.get("technical"),
                "open_questions": self._filter_open_questions(open_questions, domain="technical"),
            },
            "branding": {
                "messaging": resolved_facets.get("messaging"),
                "topic_summary": confirmed.get("branding"),
                "open_questions": self._filter_open_questions(open_questions, domain="branding"),
            },
            "pricing": {
                "pricing": resolved_facets.get("pricing"),
                "topic_summary": confirmed.get("pricing"),
                "customer_questions_summary": confirmed.get("customer_questions"),
                "objections_summary": confirmed.get("objections"),
                "open_questions": self._filter_open_questions(open_questions, domain="pricing"),
            },
        }

    def _filter_open_questions(
        self,
        open_questions: List[Dict[str, Any]],
        *,
        domain: str,
    ) -> List[Dict[str, Any]]:
        topic_map = {
            "customer_questions": {"customer_questions"},
            "sales_process": {"sales_process"},
            "product_demos": {"product_demos"},
            "ideal_customer": {"ideal_customer"},
            "objections": {"objections"},
            "technical": {"technical"},
            "branding": {"branding"},
            "product_overview": {"product_overview"},
            "pricing": {"pricing", "customer_questions", "objections"},
        }
        topic_ids = topic_map.get(domain, set())
        filtered = []
        for item in open_questions or []:
            if not isinstance(item, dict):
                continue
            topic_id = str(item.get("topic_id") or "")
            if topic_id in topic_ids:
                filtered.append(item)
        return filtered

    async def _build_demo_strategy(
        self,
        interviewer,
    ) -> Dict[str, Any]:
        """Build canonical video/demo knowledge from selected videos and video overview."""
        video_overview = getattr(interviewer, "video_overview", None) or {}
        overview_facets = video_overview.get("facets", {}) if isinstance(video_overview, dict) else {}
        video_content = overview_facets.get("video_content", {}) if isinstance(overview_facets, dict) else {}
        selected_video_ids_raw = getattr(interviewer, "selected_video_ids", None) or []

        strategy: Dict[str, Any] = {
            "selected_video_ids": [str(video_id) for video_id in selected_video_ids_raw],
            "overview": video_overview.get("overview", "") if isinstance(video_overview, dict) else "",
            "demo_flow_summary": video_content.get("demo_flow_summary", ""),
            "product_capabilities": video_content.get("product_capabilities", []) or [],
            "key_topics": video_content.get("key_topics", []) or [],
            "evidence_segments": [],
        }

        selected_video_ids = [UUID(str(video_id)) for video_id in selected_video_ids_raw]
        if not selected_video_ids:
            return strategy

        segment_repo = VideoSegmentRepository(self.db_session)
        for video_id in selected_video_ids:
            segments = await segment_repo.get_overview_segments(video_id)
            if not segments:
                segments = await segment_repo.get_all_for_video(video_id)

            for segment in segments[:5]:
                strategy["evidence_segments"].append(
                    {
                        "video_id": str(video_id),
                        "segment_id": str(segment.id),
                        "label": segment.label,
                        "description": segment.description or segment.visual_description,
                        "overview_position": segment.overview_position,
                        "content_type": segment.content_type,
                    }
                )

        return strategy

    async def _build_video_source_map(
        self,
        interviewer,
    ) -> List[Dict[str, Any]]:
        """Build stable provenance entries for video-backed knowledge."""
        demo_strategy = await self._build_demo_strategy(interviewer)
        return [
            {
                "video_id": item.get("video_id"),
                "segment_id": item.get("segment_id"),
                "label": item.get("label"),
                "overview_position": item.get("overview_position"),
            }
            for item in demo_strategy.get("evidence_segments", [])
        ]

    def _extract_open_questions(
        self,
        synthesis: Dict[str, Any],
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        confidence = synthesis.get("confidence_assessment", {}) if isinstance(synthesis, dict) else {}
        open_questions: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []

        for item in confidence.get("unknown", []) or []:
            if isinstance(item, dict):
                open_questions.append(
                    {
                        "topic_id": item.get("topic_id"),
                        "topic_name": self._topic_name_for_id(item.get("topic_id")),
                        "question": item.get("question") or item.get("area"),
                        "source": "synthesis_unknown",
                    }
                )
            else:
                open_questions.append(
                    {
                        "question": item,
                        "source": "synthesis_unknown",
                    }
                )

        for conflict in confidence.get("conflicts", []) or []:
            if isinstance(conflict, dict):
                conflicts.append(conflict)
                question = conflict.get("question_to_ask") or conflict.get("topic")
                if question:
                    open_questions.append(
                        {
                            "topic_id": conflict.get("topic_id"),
                            "topic_name": self._topic_name_for_id(conflict.get("topic_id")),
                            "topic": conflict.get("topic"),
                            "question": question,
                            "source": "synthesis_conflict",
                        }
                    )
            else:
                conflicts.append({"topic": str(conflict)})
                open_questions.append(
                    {
                        "question": str(conflict),
                        "source": "synthesis_conflict",
                    }
                )

        return open_questions, conflicts

    def _merge_open_questions(
        self,
        existing: List[Any],
        incoming: List[Any],
    ) -> List[Any]:
        merged: List[Any] = []
        seen = set()
        for item in list(existing or []) + list(incoming or []):
            key = str(item)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
        return merged
