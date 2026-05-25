"""
Interviewer Service.

Orchestrates the simplified interviewer creation flow:
1. Generate unique token
2. Process URLs (Exa + facet extraction)
3. Generate interview rubric
4. Return shareable link
"""

import json
import logging
import os
import secrets
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Dict, Any, Optional, List
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from db.postgres.postgres_session import get_postgres_session
from db.models.onboarding_interviewer import OnboardingInterviewer
from db.models.organization_video import OrganizationVideo
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.organization_video_repository import OrganizationVideoRepository
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from knowledge.service import KnowledgeAssetService
from knowledge.documentation_source_sync_service import crawl_and_sync_documentation_source
from storage.service import StorageService
from .url_extractor import UrlContentExtractor
from .pdf_extractor import PdfContentExtractor
from .video_processor import OnboardingVideoProcessor
from .interview_planner_service import InterviewPlannerService
from .knowledge_profile_service import (
    KnowledgeProfileService,
    PROMPT_IMPACT_RULES,
    PROMPT_IMPACT_SEVERITY_ORDER,
)
from .synthesis_service import AssetSynthesisService
from db.repositories.interviewer_ingestion_batch_repository import InterviewerIngestionBatchRepository

logger = logging.getLogger(__name__)

# Maximum retries for token generation (collision avoidance)
MAX_TOKEN_RETRIES = 5
_BACKGROUND_ONBOARDING_TASKS: set[asyncio.Task[Any]] = set()

REMOVAL_FACET_TOPIC_MAP: Dict[str, List[str]] = {
    "product": ["product_overview"],
    "value_propositions": ["product_overview", "branding"],
    "features": ["product_overview", "customer_questions"],
    "messaging": ["branding"],
    "calls_to_action": ["sales_process"],
    "use_cases": ["sales_process", "ideal_customer"],
    "target_audience": ["ideal_customer"],
    "objections": ["objections", "pricing"],
    "integrations": ["technical"],
    "pricing": ["pricing", "customer_questions"],
    "demo_video_context": ["product_demos"],
}


class InterviewerService:
    """Service for creating and managing interviewer links."""

    def __init__(
        self,
        db_session: AsyncSession,
        storage: Optional[StorageService] = None,
    ):
        self.db_session = db_session
        self.repository = OnboardingRepository(db_session)
        self.url_extractor = UrlContentExtractor()
        self.planner = InterviewPlannerService(db_session)
        self._storage = storage

    @property
    def storage(self) -> StorageService:
        """Lazily create storage dependency so non-storage code paths stay testable."""
        if self._storage is None:
            self._storage = StorageService()
        return self._storage

    def _schedule_background_job(self, coroutine) -> None:
        """Schedule a background onboarding job."""
        task = asyncio.create_task(coroutine)
        _BACKGROUND_ONBOARDING_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_ONBOARDING_TASKS.discard)

    async def start_create_interviewer_job(
        self,
        organization_id: UUID,
        user_id: UUID,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        file_uploads: Optional[List[Dict[str, str]]] = None,
        name: Optional[str] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
    ) -> OnboardingInterviewer:
        """Create or reuse the primary training workspace and process sources in the background."""
        existing_primary = await self.repository.get_primary_interviewer_by_organization(organization_id)
        if existing_primary:
            existing_video_ids = [
                UUID(str(video_id))
                for video_id in (getattr(existing_primary, "selected_video_ids", None) or [])
            ]
            await self._validate_selected_video_ids(
                organization_id=organization_id,
                selected_video_ids=existing_video_ids + list(selected_video_ids or []),
            )
            if not getattr(existing_primary, "is_primary", False):
                existing_primary = await self.repository.update_interviewer(
                    existing_primary.id,
                    is_primary=True,
                )
            if name and name.strip() and name.strip() != existing_primary.name:
                existing_primary = await self.repository.update_interviewer(
                    existing_primary.id,
                    name=name.strip(),
                )
            existing_primary = await self.repository.update_interviewer(
                existing_primary.id,
                processing_status="processing",
                processing_error=None,
            )
            await self.db_session.commit()
            setattr(existing_primary, "reused_existing", True)
            self._schedule_background_job(
                self._run_ingest_job(
                    interviewer_id=existing_primary.id,
                    user_id=user_id,
                    website_url=website_url,
                    knowledge_base_url=knowledge_base_url,
                    file_uploads=file_uploads,
                    selected_video_ids=selected_video_ids,
                    knowledge_asset_ids=knowledge_asset_ids,
                    trigger_type="asset_attach",
                )
            )
            return existing_primary

        validated_video_ids = await self._validate_selected_video_ids(
            organization_id=organization_id,
            selected_video_ids=selected_video_ids,
        )
        interviewer = await self._create_primary_interviewer_record(
            organization_id=organization_id,
            user_id=user_id,
            website_url=website_url,
            knowledge_base_url=knowledge_base_url,
            name=name,
            selected_video_ids=validated_video_ids,
        )
        setattr(interviewer, "reused_existing", False)
        self._schedule_background_job(
            self._run_initial_processing_job(
                interviewer_id=interviewer.id,
                organization_id=organization_id,
                user_id=user_id,
                website_url=website_url,
                knowledge_base_url=knowledge_base_url,
                file_uploads=file_uploads,
                name=name,
                selected_video_ids=validated_video_ids,
                knowledge_asset_ids=knowledge_asset_ids,
            )
        )
        return interviewer

    async def start_ingest_new_knowledge_job(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        file_uploads: Optional[List[Dict[str, str]]] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
        trigger_type: str = "asset_attach",
    ) -> OnboardingInterviewer:
        """Kick off incremental interviewer ingestion in the background."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")
        existing_video_ids = [
            UUID(str(video_id))
            for video_id in (getattr(interviewer, "selected_video_ids", None) or [])
        ]
        await self._validate_selected_video_ids(
            organization_id=interviewer.organization_id,
            selected_video_ids=existing_video_ids + list(selected_video_ids or []),
        )

        await self.repository.update_interviewer(
            interviewer.id,
            processing_status="processing",
            processing_error=None,
        )
        await self.db_session.commit()
        interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
        self._schedule_background_job(
            self._run_ingest_job(
                interviewer_id=interviewer_id,
                user_id=user_id,
                website_url=website_url,
                knowledge_base_url=knowledge_base_url,
                file_uploads=file_uploads,
                selected_video_ids=selected_video_ids,
                knowledge_asset_ids=knowledge_asset_ids,
                trigger_type=trigger_type,
            )
        )
        return interviewer

    async def start_reingest_job(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        mode: str = "full_rebuild",
    ) -> OnboardingInterviewer:
        """Kick off interviewer reingestion in the background."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")
        await self.repository.update_interviewer(
            interviewer.id,
            processing_status="processing",
            processing_error=None,
        )
        await self.db_session.commit()
        interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
        self._schedule_background_job(
            self._run_reingest_job(
                interviewer_id=interviewer_id,
                user_id=user_id,
                mode=mode,
            )
        )
        return interviewer

    async def start_consolidation_job(
        self,
        *,
        target_interviewer_id: UUID,
        source_interviewer_ids: List[UUID],
        user_id: UUID,
    ) -> OnboardingInterviewer:
        """Kick off legacy interviewer consolidation in the background."""
        interviewer = await self.repository.get_interviewer_by_id(target_interviewer_id)
        if not interviewer:
            raise ValueError(f"Target interviewer {target_interviewer_id} not found")
        normalized_source_ids: List[UUID] = []
        seen_source_ids = set()
        for source_id in source_interviewer_ids or []:
            parsed_id = UUID(str(source_id))
            if parsed_id == interviewer.id or parsed_id in seen_source_ids:
                continue
            seen_source_ids.add(parsed_id)
            source = await self.repository.get_interviewer_by_id(parsed_id)
            if not source:
                raise ValueError(f"Source interviewer {parsed_id} not found")
            if source.organization_id != interviewer.organization_id:
                raise ValueError("All interviewers in a consolidation must belong to the same organization")
            normalized_source_ids.append(parsed_id)
        if not normalized_source_ids:
            raise ValueError("At least one legacy interviewer is required for consolidation")
        await self.repository.update_interviewer(
            interviewer.id,
            processing_status="processing",
            processing_error=None,
        )
        await self.db_session.commit()
        interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
        self._schedule_background_job(
            self._run_consolidation_job(
                target_interviewer_id=target_interviewer_id,
                source_interviewer_ids=normalized_source_ids,
                user_id=user_id,
            )
        )
        return interviewer

    async def start_remove_knowledge_job(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        remove_website: bool = False,
        remove_knowledge_base: bool = False,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
    ) -> OnboardingInterviewer:
        """Kick off training-source removal in the background."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        plan = await self._build_source_removal_plan(
            interviewer,
            remove_website=remove_website,
            remove_knowledge_base=remove_knowledge_base,
            selected_video_ids=selected_video_ids,
            knowledge_asset_ids=knowledge_asset_ids,
        )
        await self.repository.update_interviewer(
            interviewer.id,
            website_url=plan["website_url"],
            knowledge_base_url=plan["knowledge_base_url"],
            selected_video_ids=plan["remaining_video_ids"],
            knowledge_asset_ids=plan["remaining_asset_ids"],
            processing_status="processing",
            processing_error=None,
        )
        await self.db_session.commit()
        interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
        self._schedule_background_job(
            self._run_remove_knowledge_job(
                interviewer_id=interviewer.id,
                user_id=user_id,
                remove_website=remove_website,
                remove_knowledge_base=remove_knowledge_base,
                selected_video_ids=selected_video_ids,
                knowledge_asset_ids=knowledge_asset_ids,
            )
        )
        return interviewer

    async def create_interviewer(
        self,
        organization_id: UUID,
        user_id: UUID,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        file_uploads: Optional[List[Dict[str, str]]] = None,
        name: Optional[str] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
    ) -> OnboardingInterviewer:
        """
        Create a new interviewer with processed sources and generated rubric.

        This is synchronous from the caller's perspective — the admin waits
        while sources are processed and the rubric is generated.

        Args:
            organization_id: The org creating this interviewer
            user_id: The admin user creating it
            website_url: Optional website URL to scrape
            knowledge_base_url: Optional knowledge base URL
            file_uploads: Optional file uploads (PDFs, videos)
            name: Optional display name for the interviewer
            knowledge_asset_ids: Optional org-level knowledge asset IDs

        Returns:
            The created OnboardingInterviewer with token, content, and rubric
        """
        logger.info(
            "Creating or updating primary interviewer for org %s with URL: %s",
            organization_id,
            website_url or "(none)",
        )

        existing_primary = await self.repository.get_primary_interviewer_by_organization(organization_id)
        if existing_primary:
            logger.info(
                "Reusing existing primary interviewer %s for organization %s",
                existing_primary.id,
                organization_id,
            )
            if not getattr(existing_primary, "is_primary", False):
                existing_primary = await self.repository.update_interviewer(
                    existing_primary.id,
                    is_primary=True,
                )
                await self.db_session.commit()
            interviewer = await self.ingest_new_knowledge(
                existing_primary.id,
                user_id=user_id,
                website_url=website_url,
                knowledge_base_url=knowledge_base_url,
                file_uploads=file_uploads,
                selected_video_ids=selected_video_ids,
                knowledge_asset_ids=knowledge_asset_ids,
                trigger_type="asset_attach",
            )
            if name and name.strip() and name.strip() != interviewer.name:
                interviewer = await self.repository.update_interviewer(
                    interviewer.id,
                    name=name.strip(),
                )
                await self.db_session.commit()
            setattr(interviewer, "reused_existing", True)
            return interviewer

        validated_video_ids = await self._validate_selected_video_ids(
            organization_id=organization_id,
            selected_video_ids=selected_video_ids,
        )
        interviewer = await self._create_primary_interviewer_record(
            organization_id=organization_id,
            user_id=user_id,
            website_url=website_url,
            knowledge_base_url=knowledge_base_url,
            name=name,
            selected_video_ids=validated_video_ids,
        )
        try:
            interviewer = await self._complete_initial_interviewer_setup(
                interviewer_id=interviewer.id,
                organization_id=organization_id,
                user_id=user_id,
                website_url=website_url,
                knowledge_base_url=knowledge_base_url,
                file_uploads=file_uploads,
                name=name,
                selected_video_ids=validated_video_ids,
                knowledge_asset_ids=knowledge_asset_ids,
            )
            setattr(interviewer, "reused_existing", False)
            return interviewer
        except Exception:
            raise

    async def ingest_new_knowledge(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        file_uploads: Optional[List[Dict[str, str]]] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
        seed_profile: bool = True,
        trigger_type: str = "asset_attach",
        refresh_asset_files: bool = False,
        replace_existing_sources: bool = False,
    ) -> OnboardingInterviewer:
        """
        Attach new sources to an existing interviewer as a fresh ingestion batch.

        This updates the interviewer's cached extraction/synthesis/rubric while
        preserving the canonical confirmed knowledge profile upstream.
        """
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        effective_website_url = (
            website_url
            if (replace_existing_sources or website_url is not None)
            else interviewer.website_url
        )
        effective_knowledge_base_url = (
            knowledge_base_url
            if (replace_existing_sources or knowledge_base_url is not None)
            else interviewer.knowledge_base_url
        )
        existing_video_ids = [UUID(str(video_id)) for video_id in (interviewer.selected_video_ids or [])]
        requested_video_ids = (
            list(selected_video_ids or [])
            if replace_existing_sources
            else existing_video_ids + list(selected_video_ids or [])
        )
        validated_video_ids = await self._validate_selected_video_ids(
            organization_id=interviewer.organization_id,
            selected_video_ids=requested_video_ids,
        )
        existing_asset_ids = [UUID(str(asset_id)) for asset_id in (interviewer.knowledge_asset_ids or [])]
        merged_asset_ids = (
            self._merge_uuid_lists([], knowledge_asset_ids or [])
            if replace_existing_sources
            else self._merge_uuid_lists(existing_asset_ids, knowledge_asset_ids or [])
        )
        existing_profile = interviewer.knowledge_profile
        existing_confidence = (
            getattr(existing_profile, "confidence_by_area", {})
            if existing_profile else {}
        ) or {}
        existing_open_questions = (
            getattr(existing_profile, "open_questions", [])
            if existing_profile else []
        ) or []
        website_changed = replace_existing_sources or refresh_asset_files or (
            website_url is not None and website_url != interviewer.website_url
        )
        knowledge_base_changed = replace_existing_sources or refresh_asset_files or (
            knowledge_base_url is not None and knowledge_base_url != interviewer.knowledge_base_url
        )
        added_video_ids = (
            list(validated_video_ids)
            if refresh_asset_files or replace_existing_sources
            else [video_id for video_id in validated_video_ids if video_id not in existing_video_ids]
        )
        added_asset_ids = (
            list(merged_asset_ids)
            if refresh_asset_files or replace_existing_sources
            else [asset_id for asset_id in merged_asset_ids if asset_id not in existing_asset_ids]
        )

        await self.repository.update_interviewer(
            interviewer.id,
            processing_status="processing",
        )
        await self.db_session.commit()

        try:
            can_apply_delta = (
                not replace_existing_sources
                and not refresh_asset_files
                and not website_changed
                and not knowledge_base_changed
            )
            base_content: Dict[str, Any] = (
                dict(interviewer.extracted_content or {})
                if can_apply_delta
                else {}
            )
            base_facets: Dict[str, Any] = (
                dict(interviewer.facets or {})
                if can_apply_delta
                else {}
            )
            base_video_overview = interviewer.video_overview if can_apply_delta else None
            all_content, all_facets, demo_video_facets = await self._process_sources(
                effective_website_url if not can_apply_delta else None,
                effective_knowledge_base_url if not can_apply_delta else None,
                file_uploads,
                interviewer_id=interviewer.id,
                selected_video_ids=(
                    validated_video_ids
                    if refresh_asset_files or added_video_ids
                    else None
                ),
                organization_id=interviewer.organization_id,
                knowledge_asset_ids=merged_asset_ids if not can_apply_delta else added_asset_ids,
                user_id=user_id,
                refresh_asset_files=refresh_asset_files,
            )
            video_overview = all_content.pop("video_overview", None)
            merged_content = (
                self._merge_extracted_content(base_content, all_content)
                if can_apply_delta
                else all_content
            )
            merged_facets = (
                self._merge_facets(base_facets, all_facets)
                if can_apply_delta
                else all_facets
            )
            if can_apply_delta and added_video_ids:
                if demo_video_facets:
                    merged_facets["demo_video_context"] = demo_video_facets
                else:
                    merged_facets.pop("demo_video_context", None)
            effective_video_overview = (
                video_overview
                if video_overview is not None
                else base_video_overview
            )
            synthesis = await self._run_synthesis(merged_content, merged_facets)
            rubric = self._generate_rubric_from_facets(
                merged_facets,
                synthesis=synthesis,
                demo_video_facets=demo_video_facets or (merged_facets or {}).get("demo_video_context"),
                website_url=effective_website_url,
                knowledge_base_url=effective_knowledge_base_url,
                file_uploads=file_uploads,
                knowledge_asset_ids=merged_asset_ids,
                selected_video_ids=validated_video_ids,
                existing_confidence=existing_confidence,
                existing_open_questions=existing_open_questions,
            )

            derived_name = self._derive_name(
                merged_content,
                merged_facets,
                synthesis=synthesis,
                provided_name=interviewer.name,
            )

            await self.repository.update_interviewer(
                interviewer.id,
                website_url=effective_website_url,
                knowledge_base_url=effective_knowledge_base_url,
                processing_status="completed",
                processing_error=None,
                extracted_content=merged_content,
                facets=merged_facets,
                synthesis=synthesis,
                interview_rubric=rubric,
                name=derived_name,
                video_overview=effective_video_overview,
                selected_video_ids=[str(video_id) for video_id in validated_video_ids],
                knowledge_asset_ids=[str(asset_id) for asset_id in merged_asset_ids],
            )
            await self.db_session.commit()

            interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
            if seed_profile:
                profile_service = KnowledgeProfileService(self.db_session)
                await profile_service.seed_from_interviewer(
                    interviewer.id,
                    created_by_user_id=user_id,
                    knowledge_asset_ids=[
                        UUID(str(asset_id))
                        for asset_id in (interviewer.knowledge_asset_ids or [])
                    ],
                    trigger_type=trigger_type,
                )
                await self.db_session.commit()
            return interviewer
        except Exception as exc:
            logger.error("Failed to ingest new knowledge for interviewer %s: %s", interviewer.id, exc)
            await self.db_session.rollback()
            await self.repository.update_interviewer(
                interviewer.id,
                processing_status="failed",
                processing_error=str(exc),
            )
            await self.db_session.commit()
            raise

    async def reingest_interviewer(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        mode: str = "full_rebuild",
    ) -> OnboardingInterviewer:
        """
        Re-run the interviewer's existing sources and rebuild canonical knowledge.

        Modes:
        - refresh_sources: rerun extraction/synthesis/rubric from existing sources only
        - rebuild_profile: rebuild canonical profile from current interviewer snapshot + past sessions
        - full_rebuild: rerun sources, then rebuild canonical profile from history
        """
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        valid_modes = {"refresh_sources", "rebuild_profile", "full_rebuild"}
        if mode not in valid_modes:
            raise ValueError(f"Unsupported reingest mode: {mode}")

        if mode in {"refresh_sources", "full_rebuild"}:
            existing_video_ids = [
                UUID(str(video_id))
                for video_id in (interviewer.selected_video_ids or [])
            ]
            existing_asset_ids = [
                UUID(str(asset_id))
                for asset_id in (interviewer.knowledge_asset_ids or [])
            ]
            interviewer = await self.ingest_new_knowledge(
                interviewer_id=interviewer.id,
                user_id=user_id,
                website_url=interviewer.website_url,
                knowledge_base_url=interviewer.knowledge_base_url,
                file_uploads=None,
                selected_video_ids=existing_video_ids,
                knowledge_asset_ids=existing_asset_ids,
                seed_profile=(mode == "refresh_sources"),
                trigger_type="reingest",
                refresh_asset_files=True,
            )

        if mode in {"rebuild_profile", "full_rebuild"}:
            profile_service = KnowledgeProfileService(self.db_session)
            await profile_service.rebuild_profile_from_history(
                interviewer.id,
                created_by_user_id=user_id,
                trigger_type="reingest",
                replay_completed_sessions=True,
            )
            await self.db_session.commit()
            interviewer = await self.repository.get_interviewer_by_id(interviewer.id)

        return interviewer

    async def consolidate_interviewers(
        self,
        *,
        target_interviewer_id: UUID,
        source_interviewer_ids: List[UUID],
        user_id: UUID,
    ) -> OnboardingInterviewer:
        """Consolidate legacy interviewer records into the target primary training workspace."""
        target = await self.repository.get_interviewer_by_id(target_interviewer_id)
        if not target:
            raise ValueError(f"Target interviewer {target_interviewer_id} not found")

        source_ids = []
        seen_ids = set()
        for interviewer_id in source_interviewer_ids or []:
            parsed_id = UUID(str(interviewer_id))
            if parsed_id == target.id or parsed_id in seen_ids:
                continue
            seen_ids.add(parsed_id)
            source_ids.append(parsed_id)
        if not source_ids:
            raise ValueError("At least one legacy interviewer is required for consolidation")

        source_interviewers: List[OnboardingInterviewer] = []
        for source_id in source_ids:
            interviewer = await self.repository.get_interviewer_by_id(source_id)
            if not interviewer:
                raise ValueError(f"Source interviewer {source_id} not found")
            if interviewer.organization_id != target.organization_id:
                raise ValueError("All interviewers in a consolidation must belong to the same organization")
            source_interviewers.append(interviewer)

        merged_asset_ids = self._merge_uuid_lists(
            [UUID(str(asset_id)) for asset_id in (target.knowledge_asset_ids or [])],
            [
                UUID(str(asset_id))
                for interviewer in source_interviewers
                for asset_id in (interviewer.knowledge_asset_ids or [])
            ],
        )
        merged_video_ids = self._merge_uuid_lists(
            [UUID(str(video_id)) for video_id in (target.selected_video_ids or [])],
            [
                UUID(str(video_id))
                for interviewer in source_interviewers
                for video_id in (interviewer.selected_video_ids or [])
            ],
        )

        effective_website_url = target.website_url or next(
            (interviewer.website_url for interviewer in source_interviewers if interviewer.website_url),
            None,
        )
        effective_knowledge_base_url = target.knowledge_base_url or next(
            (interviewer.knowledge_base_url for interviewer in source_interviewers if interviewer.knowledge_base_url),
            None,
        )

        target = await self.ingest_new_knowledge(
            interviewer_id=target.id,
            user_id=user_id,
            website_url=effective_website_url,
            knowledge_base_url=effective_knowledge_base_url,
            selected_video_ids=merged_video_ids,
            knowledge_asset_ids=merged_asset_ids,
            trigger_type="consolidation",
        )

        batch_repo = InterviewerIngestionBatchRepository(self.db_session)
        latest_batches = await batch_repo.list_by_interviewer(target.id, limit=1)
        batch_id = latest_batches[0].id if latest_batches else None

        profile_service = KnowledgeProfileService(self.db_session)
        sessions_to_replay = []
        for interviewer in source_interviewers:
            sessions = await self.repository.get_sessions_by_interviewer(interviewer.id, limit=None)
            sessions_to_replay.extend(
                [session for session in sessions if session.phase == "completed"]
            )

        sessions_to_replay.sort(key=lambda session: session.created_at)
        for session in sessions_to_replay:
            await profile_service.merge_session_into_interviewer_profile(
                session.id,
                target_interviewer_id=target.id,
                merge_reason="consolidation",
                ingestion_batch_id=batch_id,
                persist_session_updates=False,
            )

        for interviewer in source_interviewers:
            await self.repository.update_interviewer(
                interviewer.id,
                is_active=False,
                is_primary=False,
            )

        await self.repository.update_interviewer(
            target.id,
            is_primary=True,
            is_active=True,
        )
        await self.db_session.commit()
        refreshed_target = await self.repository.get_interviewer_by_id(target.id)
        if not refreshed_target:
            raise ValueError(f"Failed to load consolidated interviewer {target.id}")
        return refreshed_target

    async def preview_knowledge_removal(
        self,
        interviewer_id: UUID,
        *,
        remove_website: bool = False,
        remove_knowledge_base: bool = False,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
    ) -> Dict[str, Any]:
        """Preview canonical knowledge impact before detaching sources."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        plan = await self._build_source_removal_plan(
            interviewer,
            remove_website=remove_website,
            remove_knowledge_base=remove_knowledge_base,
            selected_video_ids=selected_video_ids,
            knowledge_asset_ids=knowledge_asset_ids,
        )
        current_profile = interviewer.knowledge_profile or SimpleNamespace(
            version=0,
            confidence_by_area={},
            open_questions=[],
            knowledge_profile={"confirmed_topic_summaries": {}},
        )
        impacted_topic_ids = self._infer_removal_impacted_topics(
            interviewer,
            removed_sources=plan["removed_sources"],
        )
        reopened_questions = self._build_reopened_questions_for_topics(
            current_profile.open_questions or [],
            impacted_topic_ids,
        )
        projected_profile = SimpleNamespace(
            version=int(getattr(current_profile, "version", 0) or 0),
            confidence_by_area=getattr(current_profile, "confidence_by_area", {}) or {},
            open_questions=reopened_questions,
            knowledge_profile=getattr(current_profile, "knowledge_profile", {}) or {},
        )
        knowledge_at_risk = self._build_knowledge_at_risk_for_topics(
            current_profile,
            impacted_topic_ids,
        )
        prompt_impact = self._build_prompt_impact_for_topics(
            interviewer,
            impacted_topic_ids,
            current_profile_version=int(getattr(current_profile, "version", 0) or 0),
        )

        return {
            "interviewer_id": interviewer.id,
            "removed_sources": plan["removed_sources"],
            "remaining_sources": plan["remaining_sources"],
            "current_profile": self._serialize_profile_summary(current_profile),
            "projected_profile": self._serialize_profile_summary(projected_profile),
            "knowledge_at_risk": knowledge_at_risk,
            "reopened_questions": reopened_questions,
            "prompt_impact": prompt_impact,
        }

    async def remove_knowledge_sources(
        self,
        interviewer_id: UUID,
        *,
        user_id: UUID,
        remove_website: bool = False,
        remove_knowledge_base: bool = False,
        selected_video_ids: Optional[List[UUID]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
    ) -> OnboardingInterviewer:
        """Detach sources from a workspace and rebuild canonical knowledge from what remains."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")

        plan = await self._build_source_removal_plan(
            interviewer,
            remove_website=remove_website,
            remove_knowledge_base=remove_knowledge_base,
            selected_video_ids=selected_video_ids,
            knowledge_asset_ids=knowledge_asset_ids,
        )

        interviewer = await self.ingest_new_knowledge(
            interviewer_id=interviewer.id,
            user_id=user_id,
            website_url=plan["website_url"],
            knowledge_base_url=plan["knowledge_base_url"],
            file_uploads=None,
            selected_video_ids=plan["remaining_video_ids"],
            knowledge_asset_ids=plan["remaining_asset_ids"],
            seed_profile=False,
            trigger_type="source_removal",
            refresh_asset_files=False,
            replace_existing_sources=True,
        )

        profile_service = KnowledgeProfileService(self.db_session)
        await profile_service.rebuild_profile_from_history(
            interviewer.id,
            created_by_user_id=user_id,
            trigger_type="source_removal",
            replay_completed_sessions=True,
        )
        await self.db_session.commit()
        refreshed = await self.repository.get_interviewer_by_id(interviewer.id)
        if not refreshed:
            raise ValueError(f"Failed to load interviewer {interviewer.id} after source removal")
        return refreshed

    async def _build_source_removal_plan(
        self,
        interviewer,
        *,
        remove_website: bool,
        remove_knowledge_base: bool,
        selected_video_ids: Optional[List[UUID]],
        knowledge_asset_ids: Optional[List[UUID]],
    ) -> Dict[str, Any]:
        existing_asset_ids = [UUID(str(asset_id)) for asset_id in (interviewer.knowledge_asset_ids or [])]
        existing_video_ids = [UUID(str(video_id)) for video_id in (interviewer.selected_video_ids or [])]
        requested_asset_ids = [UUID(str(asset_id)) for asset_id in (knowledge_asset_ids or [])]
        requested_video_ids = [UUID(str(video_id)) for video_id in (selected_video_ids or [])]

        if not remove_website and not remove_knowledge_base and not requested_asset_ids and not requested_video_ids:
            raise ValueError("Select at least one source to remove")
        if remove_website and not interviewer.website_url:
            raise ValueError("This training workspace does not have a website source")
        if remove_knowledge_base and not interviewer.knowledge_base_url:
            raise ValueError("This training workspace does not have a knowledge base source")

        invalid_asset_ids = sorted(
            {str(asset_id) for asset_id in requested_asset_ids if asset_id not in existing_asset_ids}
        )
        if invalid_asset_ids:
            raise ValueError("Cannot remove unknown knowledge assets: " + ", ".join(invalid_asset_ids))
        invalid_video_ids = sorted(
            {str(video_id) for video_id in requested_video_ids if video_id not in existing_video_ids}
        )
        if invalid_video_ids:
            raise ValueError("Cannot remove unknown selected videos: " + ", ".join(invalid_video_ids))

        asset_repo = KnowledgeAssetRepository(self.db_session)
        existing_assets = (
            await asset_repo.get_by_ids(existing_asset_ids, interviewer.organization_id)
            if existing_asset_ids
            else []
        )
        removable_asset_ids = set(requested_asset_ids)
        requested_video_id_strings = {str(video_id) for video_id in requested_video_ids}
        if remove_website and interviewer.website_url:
            removable_asset_ids.update(
                asset.id
                for asset in existing_assets
                if asset.asset_type == "url" and asset.url == interviewer.website_url
            )
        if remove_knowledge_base and interviewer.knowledge_base_url:
            removable_asset_ids.update(
                asset.id
                for asset in existing_assets
                if asset.asset_type == "url" and asset.url == interviewer.knowledge_base_url
            )
        if requested_video_id_strings:
            removable_asset_ids.update(
                asset.id
                for asset in existing_assets
                if asset.asset_type == "video" and str(asset.url or "") in requested_video_id_strings
            )

        remaining_asset_ids = [asset_id for asset_id in existing_asset_ids if asset_id not in removable_asset_ids]
        requested_video_id_set = set(requested_video_ids)
        remaining_video_ids = [video_id for video_id in existing_video_ids if video_id not in requested_video_id_set]

        removed_sources: List[Dict[str, Any]] = []
        remaining_sources: List[Dict[str, Any]] = []

        if interviewer.website_url:
            source = {"type": "website", "label": interviewer.website_url}
            (removed_sources if remove_website else remaining_sources).append(source)
        if interviewer.knowledge_base_url:
            source = {"type": "knowledge_base", "label": interviewer.knowledge_base_url}
            (removed_sources if remove_knowledge_base else remaining_sources).append(source)

        removable_asset_id_set = {UUID(str(asset_id)) for asset_id in removable_asset_ids}
        remaining_asset_id_set = {UUID(str(asset_id)) for asset_id in remaining_asset_ids}
        for asset in existing_assets:
            source = {
                "type": asset.asset_type,
                "id": str(asset.id),
                "label": asset.title or asset.filename or asset.url or asset.asset_type,
            }
            if asset.id in removable_asset_id_set and not (
                asset.asset_type == "url"
                and (
                    (remove_website and asset.url == interviewer.website_url)
                    or (remove_knowledge_base and asset.url == interviewer.knowledge_base_url)
                )
            ):
                removed_sources.append(source)
            elif asset.id in remaining_asset_id_set:
                remaining_sources.append(source)

        for video_id in existing_video_ids:
            source = {"type": "content_video", "id": str(video_id), "label": str(video_id)}
            if video_id in requested_video_id_set:
                removed_sources.append(source)
            else:
                remaining_sources.append(source)

        return {
            "website_url": None if remove_website else interviewer.website_url,
            "knowledge_base_url": None if remove_knowledge_base else interviewer.knowledge_base_url,
            "remaining_asset_ids": remaining_asset_ids,
            "remaining_video_ids": remaining_video_ids,
            "removed_sources": removed_sources,
            "remaining_sources": remaining_sources,
            "remove_website": remove_website,
            "remove_knowledge_base": remove_knowledge_base,
        }

    def _serialize_profile_summary(self, profile) -> Dict[str, Any]:
        knowledge_profile = getattr(profile, "knowledge_profile", {}) or {}
        return {
            "version": int(getattr(profile, "version", 0) or 0),
            "confidence_by_area": getattr(profile, "confidence_by_area", {}) or {},
            "open_questions": getattr(profile, "open_questions", []) or [],
            "confirmed_topic_summaries": knowledge_profile.get("confirmed_topic_summaries", {}) or {},
        }

    def _build_knowledge_at_risk_for_topics(self, current_profile, topic_ids: List[str]) -> List[Dict[str, Any]]:
        current_topics = ((getattr(current_profile, "knowledge_profile", {}) or {}).get("confirmed_topic_summaries") or {})
        at_risk: List[Dict[str, Any]] = []
        for topic_id in topic_ids:
            current_summary = current_topics.get(topic_id)
            if not current_summary:
                continue
            current_text = str(
                (current_summary or {}).get("edited_summary") or (current_summary or {}).get("summary") or ""
            ).strip()
            at_risk.append(
                {
                    "topic_id": topic_id,
                    "topic_name": (current_summary or {}).get("topic_name") or topic_id.replace("_", " ").title(),
                    "change_type": "changed",
                    "current_summary": current_text or None,
                    "projected_summary": None,
                }
            )
        return at_risk

    def _build_reopened_questions_for_topics(
        self,
        current_open_questions: List[Dict[str, Any]],
        topic_ids: List[str],
    ) -> List[Dict[str, Any]]:
        reopened = [
            item
            for item in (current_open_questions or [])
            if isinstance(item, dict) and item.get("topic_id") in set(topic_ids)
        ]
        seen = {json.dumps(item, sort_keys=True, default=str) for item in reopened}
        for topic_id in topic_ids:
            question = {
                "topic_id": topic_id,
                "topic_name": self._topic_name_for_id(topic_id),
                "question": f"We may need to revisit {self._topic_name_for_id(topic_id).lower()} after removing this source.",
                "source": "source_removal_preview",
            }
            key = json.dumps(question, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                reopened.append(question)
        return reopened

    def _infer_removal_impacted_topics(
        self,
        interviewer,
        *,
        removed_sources: List[Dict[str, Any]],
    ) -> List[str]:
        removed_labels = self._build_removed_source_labels(removed_sources)
        facets = getattr(interviewer, "facets", {}) or {}
        impacted_topic_ids = set()

        for facet_key, value in facets.items():
            if self._facet_contains_removed_source(value, removed_labels):
                impacted_topic_ids.update(REMOVAL_FACET_TOPIC_MAP.get(facet_key, []))

        removed_types = {str(item.get("type") or "") for item in (removed_sources or [])}
        if "website" in removed_types:
            impacted_topic_ids.update(["product_overview", "branding", "sales_process"])
        if "knowledge_base" in removed_types:
            impacted_topic_ids.update(["customer_questions", "technical", "pricing"])
        if "content_video" in removed_types:
            impacted_topic_ids.add("product_demos")

        return sorted(impacted_topic_ids)

    def _build_removed_source_labels(
        self,
        removed_sources: List[Dict[str, Any]],
    ) -> set[str]:
        labels = set()
        for source in removed_sources or []:
            source_type = str(source.get("type") or "")
            label = str(source.get("label") or "").strip()
            if source_type == "website":
                labels.add("website")
            elif source_type == "knowledge_base":
                labels.add("knowledge base")
            elif source_type == "content_video":
                labels.add("demo video")
            elif label:
                labels.add(f"knowledge: {label}")
        return labels

    def _facet_contains_removed_source(
        self,
        value: Any,
        removed_labels: set[str],
    ) -> bool:
        if isinstance(value, dict):
            source_value = value.get("_source") or value.get("source")
            if isinstance(source_value, str) and source_value in removed_labels:
                return True
            return any(self._facet_contains_removed_source(child, removed_labels) for child in value.values())
        if isinstance(value, list):
            return any(self._facet_contains_removed_source(item, removed_labels) for item in value)
        return False

    def _build_prompt_impact_for_topics(
        self,
        interviewer,
        topic_ids: List[str],
        *,
        current_profile_version: int,
    ) -> Dict[str, Any]:
        changed_domain_details = []
        impacted_prompt_fields: List[str] = []
        impact_level = "none"
        for topic_id in topic_ids:
            rule = PROMPT_IMPACT_RULES.get(topic_id)
            if not rule:
                continue
            changed_domain_details.append(
                {
                    "domain": topic_id,
                    "label": rule["label"],
                    "severity": rule["severity"],
                    "prompt_fields": rule["prompt_fields"],
                }
            )
            impacted_prompt_fields.extend(rule["prompt_fields"])
            if PROMPT_IMPACT_SEVERITY_ORDER[rule["severity"]] > PROMPT_IMPACT_SEVERITY_ORDER[impact_level]:
                impact_level = rule["severity"]

        reasons = [f"{item['label']} may need to be revisited" for item in changed_domain_details]
        if not reasons:
            reasons.append("Removing this source may change canonical training knowledge.")
        return {
            "status": "stale" if changed_domain_details else "up_to_date",
            "impact_level": impact_level,
            "summary": (
                "Prompt regeneration is recommended: " + "; ".join(reasons)
                if changed_domain_details
                else "Prompt is up to date with canonical knowledge."
            ),
            "domains": [item["domain"] for item in changed_domain_details],
            "impacted_prompt_fields": sorted(set(impacted_prompt_fields)),
            "reasons": reasons,
            "assessed_at": datetime.now(timezone.utc).isoformat(),
            "profile_version": current_profile_version,
            "last_prompt_profile_version": getattr(interviewer, "last_prompt_profile_version", None),
        }

    def _topic_name_for_id(self, topic_id: Optional[str]) -> str:
        if not topic_id:
            return "General"
        rule = PROMPT_IMPACT_RULES.get(str(topic_id))
        if rule and rule.get("label"):
            return str(rule["label"])
        return str(topic_id).replace("_", " ").title()

    async def _generate_unique_token(self) -> str:
        """Generate a unique URL-safe token."""
        for _ in range(MAX_TOKEN_RETRIES):
            token = secrets.token_urlsafe(9)  # ~12 chars
            existing = await self.repository.get_interviewer_by_token(token)
            if not existing:
                return token
        raise Exception("Failed to generate unique token after retries")

    async def _create_primary_interviewer_record(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
        website_url: Optional[str],
        knowledge_base_url: Optional[str],
        name: Optional[str],
        selected_video_ids: List[UUID],
    ) -> OnboardingInterviewer:
        """Create the primary interviewer row before heavy processing begins."""
        token = await self._generate_unique_token()
        for attempt in range(MAX_TOKEN_RETRIES):
            try:
                interviewer = await self.repository.create_interviewer(
                    organization_id=organization_id,
                    created_by_user_id=user_id,
                    token=token,
                    website_url=website_url,
                    knowledge_base_url=knowledge_base_url,
                    name=name,
                    selected_video_ids=[str(vid) for vid in selected_video_ids],
                    is_primary=True,
                )
                interviewer = await self.repository.update_interviewer(
                    interviewer.id,
                    processing_status="processing",
                    processing_error=None,
                )
                await self.db_session.commit()
                return interviewer
            except IntegrityError:
                await self.db_session.rollback()
                if attempt == MAX_TOKEN_RETRIES - 1:
                    raise Exception("Failed to generate unique token after retries")
                token = await self._generate_unique_token()
        raise Exception("Failed to create interviewer")

    async def _complete_initial_interviewer_setup(
        self,
        *,
        interviewer_id: UUID,
        organization_id: UUID,
        user_id: UUID,
        website_url: Optional[str],
        knowledge_base_url: Optional[str],
        file_uploads: Optional[List[Dict[str, str]]],
        name: Optional[str],
        selected_video_ids: List[UUID],
        knowledge_asset_ids: Optional[List[UUID]],
    ) -> OnboardingInterviewer:
        """Perform the heavy initial source processing for an interviewer row."""
        interviewer = await self.repository.get_interviewer_by_id(interviewer_id)
        if not interviewer:
            raise ValueError(f"Interviewer {interviewer_id} not found")
        try:
            all_content, all_facets, demo_video_facets = await self._process_sources(
                website_url,
                knowledge_base_url,
                file_uploads,
                interviewer_id=interviewer.id,
                selected_video_ids=selected_video_ids,
                organization_id=organization_id,
                knowledge_asset_ids=knowledge_asset_ids,
                user_id=user_id,
            )
            video_overview = all_content.pop("video_overview", None)
            synthesis = await self._run_synthesis(all_content, all_facets)
            derived_name = self._derive_name(
                all_content,
                all_facets,
                synthesis=synthesis,
                provided_name=name,
            )
            rubric = self._generate_rubric_from_facets(
                all_facets,
                synthesis=synthesis,
                demo_video_facets=demo_video_facets,
                website_url=website_url,
                knowledge_base_url=knowledge_base_url,
                file_uploads=file_uploads,
                knowledge_asset_ids=knowledge_asset_ids,
                selected_video_ids=selected_video_ids,
            )
            await self.repository.update_interviewer(
                interviewer.id,
                processing_status="completed",
                processing_error=None,
                extracted_content=all_content,
                facets=all_facets,
                synthesis=synthesis,
                interview_rubric=rubric,
                name=derived_name,
                video_overview=video_overview,
            )
            await self.db_session.commit()
            interviewer = await self.repository.get_interviewer_by_id(interviewer.id)
            profile_service = KnowledgeProfileService(self.db_session)
            await profile_service.seed_from_interviewer(
                interviewer.id,
                created_by_user_id=user_id,
                knowledge_asset_ids=[
                    UUID(str(asset_id))
                    for asset_id in (interviewer.knowledge_asset_ids or [])
                ],
                trigger_type="initial_upload",
            )
            await self.db_session.commit()
            logger.info("Interviewer created: %s with token: %s", interviewer.id, interviewer.token)
            return interviewer
        except Exception as e:
            logger.error(f"Failed to create interviewer: {e}")
            await self.db_session.rollback()
            await self.repository.update_interviewer(
                interviewer.id,
                processing_status="failed",
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def _run_initial_processing_job(
        self,
        *,
        interviewer_id: UUID,
        organization_id: UUID,
        user_id: UUID,
        website_url: Optional[str],
        knowledge_base_url: Optional[str],
        file_uploads: Optional[List[Dict[str, str]]],
        name: Optional[str],
        selected_video_ids: Optional[List[UUID]],
        knowledge_asset_ids: Optional[List[UUID]],
    ) -> None:
        """Run initial interviewer processing in a background DB session.

        When the ``ASSET_EXTRACTION_USE_STEP_FUNCTIONS`` feature flag is
        enabled, this delegates the heavy extraction work to a Step Functions
        workflow (parallel Lambda invocations) instead of processing files
        sequentially in-process.
        """
        from onboarding.extraction_workflow.extraction_step_functions_client import (
            STEP_FUNCTIONS_ENABLED,
            start_extraction_execution,
        )

        if STEP_FUNCTIONS_ENABLED:
            try:
                # Run synchronous boto3 call off the event loop to avoid
                # blocking other async tasks.
                execution_arn = await asyncio.to_thread(
                    start_extraction_execution,
                    interviewer_id=str(interviewer_id),
                    organization_id=str(organization_id),
                    user_id=str(user_id),
                    website_url=website_url,
                    knowledge_base_url=knowledge_base_url,
                    file_uploads=file_uploads,
                    name=name,
                    selected_video_ids=[str(v) for v in (selected_video_ids or [])],
                    knowledge_asset_ids=[str(a) for a in (knowledge_asset_ids or [])],
                )
                logger.info(
                    "Delegated initial processing to Step Functions: %s (interviewer=%s)",
                    execution_arn, interviewer_id,
                )
                return
            except Exception:
                logger.exception(
                    "Failed to start Step Functions execution for %s — "
                    "falling back to sequential processing",
                    interviewer_id,
                )

        # Fallback: sequential in-process extraction
        try:
            async with get_postgres_session() as session:
                service = InterviewerService(session)
                validated_video_ids = await service._validate_selected_video_ids(
                    organization_id=organization_id,
                    selected_video_ids=selected_video_ids,
                )
                await service._complete_initial_interviewer_setup(
                    interviewer_id=interviewer_id,
                    organization_id=organization_id,
                    user_id=user_id,
                    website_url=website_url,
                    knowledge_base_url=knowledge_base_url,
                    file_uploads=file_uploads,
                    name=name,
                    selected_video_ids=validated_video_ids,
                    knowledge_asset_ids=knowledge_asset_ids,
                )
        except Exception:
            logger.exception("Background interviewer create job failed for %s", interviewer_id)

    async def _run_ingest_job(
        self,
        *,
        interviewer_id: UUID,
        user_id: UUID,
        website_url: Optional[str],
        knowledge_base_url: Optional[str],
        file_uploads: Optional[List[Dict[str, str]]],
        selected_video_ids: Optional[List[UUID]],
        knowledge_asset_ids: Optional[List[UUID]],
        trigger_type: str,
    ) -> None:
        """Run knowledge ingestion in a background DB session."""
        try:
            async with get_postgres_session() as session:
                service = InterviewerService(session)
                await service.ingest_new_knowledge(
                    interviewer_id,
                    user_id=user_id,
                    website_url=website_url,
                    knowledge_base_url=knowledge_base_url,
                    file_uploads=file_uploads,
                    selected_video_ids=selected_video_ids,
                    knowledge_asset_ids=knowledge_asset_ids,
                    trigger_type=trigger_type,
                )
        except Exception:
            logger.exception("Background interviewer ingest job failed for %s", interviewer_id)

    async def _run_reingest_job(
        self,
        *,
        interviewer_id: UUID,
        user_id: UUID,
        mode: str,
    ) -> None:
        """Run interviewer reingestion in a background DB session."""
        try:
            async with get_postgres_session() as session:
                service = InterviewerService(session)
                await service.reingest_interviewer(
                    interviewer_id=interviewer_id,
                    user_id=user_id,
                    mode=mode,
                )
        except Exception:
            logger.exception("Background interviewer reingest job failed for %s", interviewer_id)

    async def _run_consolidation_job(
        self,
        *,
        target_interviewer_id: UUID,
        source_interviewer_ids: List[UUID],
        user_id: UUID,
    ) -> None:
        """Run legacy interviewer consolidation in a background DB session."""
        try:
            async with get_postgres_session() as session:
                service = InterviewerService(session)
                await service.consolidate_interviewers(
                    target_interviewer_id=target_interviewer_id,
                    source_interviewer_ids=source_interviewer_ids,
                    user_id=user_id,
                )
        except Exception:
            logger.exception("Background interviewer consolidation job failed for %s", target_interviewer_id)

    async def _run_remove_knowledge_job(
        self,
        *,
        interviewer_id: UUID,
        user_id: UUID,
        remove_website: bool,
        remove_knowledge_base: bool,
        selected_video_ids: Optional[List[UUID]],
        knowledge_asset_ids: Optional[List[UUID]],
    ) -> None:
        """Run source-removal rebuilds in a background DB session."""
        try:
            async with get_postgres_session() as session:
                service = InterviewerService(session)
                await service.remove_knowledge_sources(
                    interviewer_id=interviewer_id,
                    user_id=user_id,
                    remove_website=remove_website,
                    remove_knowledge_base=remove_knowledge_base,
                    selected_video_ids=selected_video_ids,
                    knowledge_asset_ids=knowledge_asset_ids,
                )
        except Exception:
            logger.exception("Background interviewer source removal job failed for %s", interviewer_id)

    async def _validate_selected_video_ids(
        self,
        organization_id: UUID,
        selected_video_ids: Optional[List[UUID]],
    ) -> List[UUID]:
        """Ensure selected videos all belong to the organization."""
        if not selected_video_ids:
            return []

        parsed_ids: List[UUID] = []
        for video_id in selected_video_ids:
            parsed_ids.append(UUID(str(video_id)))

        unique_ids: List[UUID] = []
        seen = set()
        for video_id in parsed_ids:
            if video_id in seen:
                continue
            seen.add(video_id)
            unique_ids.append(video_id)

        video_repo = OrganizationVideoRepository(self.db_session)
        videos = await video_repo.get_by_ids(unique_ids)
        videos_by_id = {video.id: video for video in videos}
        invalid_ids: List[str] = []
        for video_id in unique_ids:
            video = videos_by_id.get(video_id)
            if video is None or video.organization_id != organization_id:
                invalid_ids.append(str(video_id))
        if invalid_ids:
            raise ValueError(
                "selected_video_ids contains videos outside the organization: "
                + ", ".join(invalid_ids)
            )

        return unique_ids

    async def _process_sources(
        self,
        website_url: Optional[str],
        knowledge_base_url: Optional[str],
        file_uploads: Optional[List[Dict[str, str]]] = None,
        interviewer_id: Optional[UUID] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        organization_id: Optional[UUID] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
        user_id: Optional[UUID] = None,
        refresh_asset_files: bool = False,
        persist_org_assets: bool = True,
    ) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """
        Process all content sources: URLs and uploaded files.
        Creates OrganizationKnowledgeAsset records (org-level, reusable).

        Returns:
            (merged_content, merged_facets, demo_video_facets)
        """
        all_content = {}
        all_facets = {}
        demo_video_facets: Dict[str, Any] = {}
        asset_repo = KnowledgeAssetRepository(self.db_session)
        created_asset_ids: List[UUID] = []

        # Process website URL (if provided)
        if website_url:
            website_result = await self.url_extractor.extract_url_content(website_url)
            all_content["website"] = website_result.get("extracted_content", {})
            all_facets = self._tag_facets(website_result.get("facets", {}), "website")

            if organization_id and persist_org_assets:
                asset_id = await self._find_or_create_org_asset(
                    asset_repo, organization_id, user_id,
                    asset_type="url", url=website_url,
                    extracted_content=website_result.get("extracted_content"),
                    facets=website_result.get("facets"),
                )
                if asset_id:
                    created_asset_ids.append(asset_id)

        # Process knowledge base URL if provided
        if knowledge_base_url:
            kb_result = await self.url_extractor.extract_url_content(knowledge_base_url)
            all_content["knowledge_base"] = kb_result.get("extracted_content", {})
            kb_facets = self._tag_facets(kb_result.get("facets", {}), "knowledge base")
            all_facets = self._merge_facets(all_facets, kb_facets)

            if organization_id and persist_org_assets:
                asset_id = await self._find_or_create_org_asset(
                    asset_repo, organization_id, user_id,
                    asset_type="url", url=knowledge_base_url,
                    extracted_content=kb_result.get("extracted_content"),
                    facets=kb_result.get("facets"),
                )
                if asset_id:
                    created_asset_ids.append(asset_id)

        # Process uploaded files
        if file_uploads:
            for i, upload in enumerate(file_uploads):
                file_type = upload.get("file_type", "")
                temp_storage_path = upload.get("storage_path", "")
                filename = upload.get("filename", f"file_{i}")
                permanent_storage_path: Optional[str] = None
                file_size_bytes: Optional[int] = None

                try:
                    if organization_id and persist_org_assets:
                        permanent_storage_path, file_size_bytes = await self._promote_uploaded_file(
                            organization_id=organization_id,
                            temp_storage_path=temp_storage_path,
                            filename=filename,
                            file_type=file_type,
                        )
                    else:
                        permanent_storage_path = temp_storage_path

                    if file_type == "pdf":
                        result = await self._process_pdf_file(permanent_storage_path, filename)
                    elif file_type == "video":
                        result = await self._process_video_file(permanent_storage_path, filename)
                    else:
                        logger.warning(f"Unknown file type: {file_type}, skipping")
                        continue

                    content_key = self._build_uploaded_content_key(
                        file_type=file_type,
                        filename=filename,
                        storage_path=permanent_storage_path or temp_storage_path,
                        index=i,
                    )
                    all_content[content_key] = result.get("extracted_content", {})
                    file_facets = result.get("facets", {})
                    if file_facets:
                        tagged = self._tag_facets(file_facets, f"{file_type}: {filename}")
                        all_facets = self._merge_facets(all_facets, tagged)
                        if file_type == "video":
                            demo_video_facets = self._merge_facets(demo_video_facets, file_facets)

                    if organization_id and persist_org_assets:
                        asset_id = await self._find_or_create_org_asset(
                            asset_repo, organization_id, user_id,
                            asset_type=file_type, filename=filename,
                            storage_path=permanent_storage_path,
                            file_size_bytes=file_size_bytes,
                            extracted_content=result.get("extracted_content"),
                            facets=result.get("facets"),
                        )
                        if asset_id:
                            created_asset_ids.append(asset_id)

                except Exception as e:
                    logger.error(f"Failed to process {file_type} file {filename}: {e}")
                    all_content[f"{file_type}_{i}_error"] = {"filename": filename, "error": str(e)}

                    if organization_id:
                        asset_id = await self._find_or_create_org_asset(
                            asset_repo, organization_id, user_id,
                            asset_type=file_type, filename=filename,
                            storage_path=permanent_storage_path,
                            file_size_bytes=file_size_bytes,
                            processing_status="failed",
                            processing_error=str(e),
                        )
                        if asset_id:
                            created_asset_ids.append(asset_id)
                finally:
                    # Only clean up the temp upload after promotion succeeded.
                    if (
                        temp_storage_path
                        and permanent_storage_path
                        and temp_storage_path != permanent_storage_path
                    ):
                        await self._delete_temp_upload(temp_storage_path)

        # Process selected Content Library videos (aggregate existing segment data)
        if selected_video_ids:
            try:
                video_overview = await self._aggregate_video_segments(
                    selected_video_ids, organization_id
                )
                # Merge video facets into all_facets
                video_facets = self._tag_facets(
                    video_overview.get("facets", {}), "demo video"
                )
                all_facets = self._merge_facets(all_facets, video_facets)
                demo_video_facets = self._merge_facets(
                    demo_video_facets,
                    video_overview.get("facets", {}) or {},
                )
                all_content["video_overview"] = video_overview

                # Create org-level asset records for each selected video
                if organization_id and persist_org_assets:
                    for vid_id in selected_video_ids:
                        asset_id = await self._find_or_create_org_asset(
                            asset_repo, organization_id, user_id,
                            asset_type="video", url=str(vid_id),
                            extracted_content={"source": "content_library", "video_id": str(vid_id)},
                        )
                        if asset_id:
                            created_asset_ids.append(asset_id)
            except Exception as e:
                logger.error(f"Failed to aggregate video segments: {e}")
                all_content["video_overview_error"] = str(e)

        # Process org-level knowledge assets (already extracted — use directly)
        if knowledge_asset_ids:
            try:
                org_assets = await asset_repo.get_by_ids(knowledge_asset_ids, organization_id)
                knowledge_asset_service = (
                    KnowledgeAssetService(self.db_session, storage=self.storage)
                    if refresh_asset_files
                    else None
                )
                from .knowledge_asset_training_expansion import build_knowledge_asset_content_entries

                for i, asset in enumerate(org_assets):
                    if (
                        refresh_asset_files
                        and asset.url_type == "documentation"
                        and asset.documentation_source_id
                    ):
                        await crawl_and_sync_documentation_source(
                            asset.documentation_source_id,
                            target_asset_ids=[asset.id],
                        )
                        self.db_session.expire_all()
                        refreshed_asset = await asset_repo.get_by_id(asset.id)
                        if refreshed_asset is not None:
                            asset = refreshed_asset
                    elif (
                        refresh_asset_files
                        and knowledge_asset_service
                        and (
                            (asset.asset_type == "url" and asset.url and asset.url.startswith("http"))
                            or (asset.storage_path and asset.asset_type in {"pdf", "video", "markdown", "text"})
                        )
                    ):
                        asset = await knowledge_asset_service.refresh_asset(asset.id)
                    if asset.processing_status != 'completed':
                        logger.warning(f"Skipping non-completed knowledge asset {asset.id}")
                        continue

                    content_entries = build_knowledge_asset_content_entries(asset, i)
                    for content_key, content_value in content_entries.items():
                        all_content[content_key] = content_value
                    asset_facets = asset.facets or {}
                    if asset_facets:
                        source_label = asset.title or asset.filename or asset.url or f"asset_{i}"
                        tagged = self._tag_facets(asset_facets, f"knowledge: {source_label}")
                        all_facets = self._merge_facets(all_facets, tagged)
            except Exception as e:
                logger.error(f"Failed to process knowledge assets: {e}")
                all_content["knowledge_assets_error"] = str(e)

        # Store all asset IDs (created + pre-existing) on the interviewer
        if demo_video_facets:
            all_facets["demo_video_context"] = demo_video_facets

        if interviewer_id and persist_org_assets:
            all_asset_ids = created_asset_ids + (knowledge_asset_ids or [])
            if all_asset_ids:
                deduped_asset_ids = []
                seen_asset_ids = set()
                for asset_id in all_asset_ids:
                    parsed_id = UUID(str(asset_id))
                    if parsed_id in seen_asset_ids:
                        continue
                    seen_asset_ids.add(parsed_id)
                    deduped_asset_ids.append(parsed_id)
                await self.repository.update_interviewer(
                    interviewer_id,
                    knowledge_asset_ids=[str(aid) for aid in deduped_asset_ids],
                )

        return all_content, all_facets, demo_video_facets

    async def _find_or_create_org_asset(
        self,
        asset_repo: KnowledgeAssetRepository,
        organization_id: UUID,
        user_id: Optional[UUID],
        asset_type: str,
        url: Optional[str] = None,
        filename: Optional[str] = None,
        storage_path: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
        extracted_content: Optional[Dict] = None,
        facets: Optional[Dict] = None,
        processing_status: str = "completed",
        processing_error: Optional[str] = None,
    ) -> Optional[UUID]:
        """Find an existing org-level asset or create a new one. Returns the asset ID."""
        try:
            # Check for existing completed asset by URL or filename
            existing = None
            if url:
                existing = await asset_repo.get_by_url(organization_id, url)
            elif storage_path:
                existing = await asset_repo.get_by_storage_path(organization_id, storage_path)

            if existing:
                logger.info(f"Reusing existing org asset {existing.id} for {url or filename}")
                return existing.id

            # Create new org-level asset
            asset = await asset_repo.create_asset(
                organization_id=organization_id,
                created_by_user_id=user_id,
                asset_type=asset_type,
                title=filename or url,
                filename=filename,
                storage_path=storage_path,
                url=url,
                file_size_bytes=file_size_bytes,
            )
            # Update with processing results
            await asset_repo.update_asset(
                asset.id,
                processing_status=processing_status,
                processing_error=processing_error,
                extracted_content=extracted_content,
                facets=facets,
                processed_at=datetime.now(timezone.utc),
            )
            return asset.id
        except Exception as e:
            logger.error(f"Failed to create org asset for {url or filename}: {e}")
            return None

    async def _process_pdf_file(
        self,
        storage_path: str,
        filename: str
    ) -> Dict[str, Any]:
        """Download and process a PDF file from storage."""
        logger.info(f"Processing PDF from storage: {filename}")

        # Verify file exists before downloading
        try:
            self.storage.get_file_info(storage_path)
        except Exception:
            raise Exception(
                f"PDF file not found in storage: {storage_path}. "
                "The upload may have failed or timed out."
            )

        pdf_bytes = self.storage.download_file(storage_path)

        max_pdf_bytes = 100 * 1024 * 1024  # 100 MB
        if len(pdf_bytes) > max_pdf_bytes:
            raise Exception(
                f"PDF file too large ({len(pdf_bytes) // (1024*1024)}MB). "
                f"Maximum size is {max_pdf_bytes // (1024*1024)}MB."
            )

        extractor = PdfContentExtractor()
        result = await extractor.extract_pdf_content(pdf_bytes, filename)
        return result

    async def _process_video_file(
        self,
        storage_path: str,
        filename: str
    ) -> Dict[str, Any]:
        """Download and process a video file from storage."""
        logger.info(f"Processing video from storage: {filename}")

        # Verify file exists before processing
        try:
            self.storage.get_file_info(storage_path)
        except Exception:
            raise Exception(
                f"Video file not found in storage: {storage_path}. "
                "The upload may have failed or timed out."
            )

        video_url = self.storage.get_public_url(storage_path)
        processor = OnboardingVideoProcessor()
        result = await processor.process_video(
            video_url=video_url,
            video_storage_path=storage_path
        )

        if result.get("status") == "failed":
            raise Exception(result.get("error", "Video processing failed"))

        facets = result.get("facets", {})
        return {
            "extracted_content": {
                "filename": filename,
                "completeness_score": result.get("completeness_score", 0),
                "source_type": "video",
                "document_type": facets.pop("document_type", "demo_video"),
                "summary": facets.pop("summary", "") or (result.get("raw_analysis") or "")[:3000],
            },
            "facets": facets
        }

    async def _promote_uploaded_file(
        self,
        *,
        organization_id: UUID,
        temp_storage_path: str,
        filename: str,
        file_type: str,
    ) -> tuple[str, int]:
        """Move a newly uploaded interviewer file into permanent knowledge storage."""
        storage_file_type = {
            "pdf": "knowledge_asset_pdf",
            "video": "knowledge_asset_video",
        }.get(file_type)
        if not storage_file_type:
            raise ValueError(f"Unsupported uploaded file type: {file_type}")

        storage_path, file_size_bytes, _ = await asyncio.to_thread(
            self.storage.promote_file,
            temp_storage_path,
            destination_file_type=storage_file_type,
            organization_id=str(organization_id),
            filename=filename,
        )
        return storage_path, file_size_bytes

    async def _delete_temp_upload(self, storage_path: str) -> None:
        """Best-effort cleanup for temporary interviewer uploads."""
        try:
            await self.storage.delete_file(storage_path)
            logger.info("Deleted temp upload: %s", storage_path)
        except Exception as exc:
            logger.warning("Failed to delete temp upload %s: %s", storage_path, exc)

    async def _aggregate_video_segments(
        self,
        video_ids: List[UUID],
        organization_id: UUID,
    ) -> Dict[str, Any]:
        """
        Aggregate existing segment metadata for selected Content Library videos.
        Uses VideoSegmentRepository to load segments, then calls Gemini for synthesis.

        Returns dict with keys: overview, facets
        """
        from db.repositories.video_segment_repository import VideoSegmentRepository
        import google.genai as genai

        segment_repo = VideoSegmentRepository(self.db_session)
        all_segments_text = []

        ownership_stmt = (
            select(OrganizationVideo.id)
            .where(
                OrganizationVideo.organization_id == organization_id,
                OrganizationVideo.id.in_(video_ids),
            )
        )
        ownership_result = await self.db_session.execute(ownership_stmt)
        owned_video_ids = {row[0] for row in ownership_result.all()}

        requested_owned_video_ids: List[UUID] = []
        for video_id in video_ids:
            if video_id not in owned_video_ids:
                logger.warning(
                    "Skipping non-org video %s for organization %s",
                    video_id,
                    organization_id,
                )
                continue
            requested_owned_video_ids.append(video_id)

        segments_by_video = await segment_repo.get_all_for_videos(requested_owned_video_ids)
        for video_id in requested_owned_video_ids:
            segments = segments_by_video.get(video_id, [])
            if not segments:
                continue
            for seg in segments:
                parts = []
                if seg.label:
                    parts.append(f"Label: {seg.label}")
                if seg.description:
                    parts.append(f"Description: {seg.description}")
                if seg.visual_description:
                    parts.append(f"Visual: {seg.visual_description}")
                if seg.speech_transcript:
                    parts.append(f"Speech: {seg.speech_transcript}")
                if seg.scene_text:
                    parts.append(f"On-screen text: {seg.scene_text}")
                if seg.ai_context:
                    parts.append(f"AI context: {seg.ai_context}")
                if parts:
                    all_segments_text.append("\n".join(parts))

        if not all_segments_text:
            return {"overview": "", "facets": {}}

        # Call Gemini preview model to synthesize
        # Matches pattern used by url_extractor, pdf_extractor, video_processor
        api_key = os.getenv("GEMINI_API_KEY")
        client = genai.Client(api_key=api_key)
        segments_block = "\n---\n".join(all_segments_text)

        prompt = (
            "You are analyzing product demo video content. "
            "Below are segments in chronological order with their metadata.\n\n"
            "Create a comprehensive JSON overview with these keys:\n"
            "- overview: holistic narrative of what the product does\n"
            "- key_topics: list of main topics covered\n"
            "- product_capabilities: list of capabilities demonstrated\n"
            "- demo_flow_summary: brief summary of the demo flow\n\n"
            f"Segments:\n{segments_block}\n\n"
            "Respond with valid JSON only."
        )

        response = await asyncio.to_thread(
            client.models.generate_content,
            model="gemini-3.1-pro-preview",
            contents=prompt,
        )

        try:
            synthesis = json.loads(response.text)
        except (json.JSONDecodeError, ValueError):
            synthesis = {"overview": response.text}

        return {
            "overview": synthesis.get("overview", ""),
            "facets": {
                "video_content": synthesis,
            },
        }

    def _tag_facets(
        self,
        facets: Dict[str, Any],
        source: str
    ) -> Dict[str, Any]:
        """Add source attribution to facet items.

        For list items (features, value_propositions, etc.), adds a 'source' field
        to each dict entry. For top-level dict values (product, messaging, etc.),
        adds a '_source' field.
        """
        tagged = {}
        for key, value in facets.items():
            if isinstance(value, list):
                tagged[key] = [
                    {**item, "source": source} if isinstance(item, dict) else item
                    for item in value
                ]
            elif isinstance(value, dict):
                tagged[key] = {**value, "_source": source}
            else:
                tagged[key] = value
        return tagged

    def _merge_facets(
        self,
        primary: Dict[str, Any],
        secondary: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Merge facets from multiple sources, preferring primary for conflicts."""
        merged = dict(primary)

        for key, value in secondary.items():
            if key not in merged:
                merged[key] = value
            elif isinstance(value, list) and isinstance(merged[key], list):
                # Merge lists, avoiding duplicates by string comparison
                existing = {str(item) for item in merged[key]}
                for item in value:
                    if str(item) not in existing:
                        merged[key].append(item)
            elif isinstance(value, dict) and isinstance(merged[key], dict):
                # Recursively merge dicts
                for subkey, subval in value.items():
                    if subkey not in merged[key]:
                        merged[key][subkey] = subval

        return merged

    def _merge_extracted_content(
        self,
        base_content: Dict[str, Any],
        delta_content: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Merge newly processed source content onto cached interviewer content."""
        merged = dict(base_content or {})
        for key, value in (delta_content or {}).items():
            merged[key] = value
        return merged

    def _build_uploaded_content_key(
        self,
        *,
        file_type: str,
        filename: str,
        storage_path: str,
        index: int,
    ) -> str:
        """Build a stable extracted-content key for uploaded interviewer files."""
        safe_filename = (filename or f"file_{index}").lower().replace(" ", "_")
        path_suffix = (storage_path or "").split("/")[-1].replace(".", "_").replace("-", "_")
        return f"upload_{file_type}_{safe_filename}_{path_suffix or index}"

    def _build_knowledge_asset_content_key(
        self,
        asset,
        index: int,
    ) -> str:
        """Build a stable extracted-content key for org knowledge assets."""
        asset_id = getattr(asset, "id", None)
        if asset_id:
            return f"knowledge_asset_{asset_id}"
        return f"knowledge_asset_{index}"

    async def _run_synthesis(
        self,
        all_content: Dict[str, Any],
        all_facets: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Run cross-document synthesis. Returns empty dict on failure (non-fatal)."""
        try:
            synthesis_service = AssetSynthesisService()
            return await synthesis_service.synthesize(all_content, all_facets)
        except Exception as e:
            logger.error(f"Synthesis failed (non-fatal, continuing without): {e}")
            return {}

    def _derive_name(
        self,
        content: Dict[str, Any],
        facets: Dict[str, Any],
        synthesis: Optional[Dict[str, Any]] = None,
        provided_name: Optional[str] = None,
    ) -> str:
        """Derive a display name from provided name, synthesis, extracted content, or fallback."""
        # 1. Use explicitly provided name if available
        if provided_name and provided_name.strip():
            return provided_name.strip()

        # 2. Try company name from synthesis
        if synthesis:
            company_name = synthesis.get("company_profile", {}).get("name")
            if company_name:
                return company_name

        # 3. Try product name from facets
        product = facets.get("product", {})
        if product.get("name"):
            return product["name"]

        # 4. Try title from website content
        website = content.get("website", {})
        if website.get("title"):
            title = website["title"]
            # Clean up common suffixes
            for sep in [" | ", " - ", " – ", " — "]:
                if sep in title:
                    return title.split(sep)[0].strip()
            return title[:50]

        return "Unnamed Interviewer"

    def _generate_rubric_from_facets(
        self,
        facets: Dict[str, Any],
        synthesis: Optional[Dict[str, Any]] = None,
        demo_video_facets: Optional[Dict[str, Any]] = None,
        website_url: Optional[str] = None,
        knowledge_base_url: Optional[str] = None,
        file_uploads: Optional[List[Dict[str, str]]] = None,
        knowledge_asset_ids: Optional[List[UUID]] = None,
        selected_video_ids: Optional[List[UUID]] = None,
        existing_confidence: Optional[Dict[str, float]] = None,
        existing_open_questions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Generate an interview rubric directly from extracted facets.

        Delegates to InterviewPlannerService.generate_rubric_from_facets
        and adds asset summary metadata. When synthesis is available,
        uses its confidence_assessment for better gap identification.
        """
        rubric = self.planner.generate_rubric_from_facets(
            facets,
            synthesis=synthesis,
            demo_video_facets=demo_video_facets,
            existing_confidence=existing_confidence,
            existing_open_questions=existing_open_questions,
        )

        # Build asset summary
        by_type: Dict[str, int] = {}
        if website_url:
            by_type["url"] = 1
        if knowledge_base_url:
            by_type["url"] = by_type.get("url", 0) + 1

        if file_uploads:
            for upload in file_uploads:
                ft = upload.get("file_type", "unknown")
                by_type[ft] = by_type.get(ft, 0) + 1
        if knowledge_asset_ids:
            by_type["knowledge_asset"] = len(knowledge_asset_ids)
        if selected_video_ids:
            by_type["content_library_video"] = len(selected_video_ids)

        total_count = sum(by_type.values())

        key_info = []
        if facets.get("product", {}).get("name"):
            key_info.append(f"Product: {facets['product']['name']}")
        if facets.get("features"):
            key_info.append(f"{len(facets['features'])} feature(s)")

        rubric["asset_summary"] = {
            "total_count": total_count,
            "by_type": by_type,
            "key_info_extracted": key_info,
        }

        return rubric

    def _merge_uuid_lists(
        self,
        primary: List[UUID],
        secondary: List[UUID],
    ) -> List[UUID]:
        """Merge UUID lists while preserving order and uniqueness."""
        merged: List[UUID] = []
        seen = set()
        for value in list(primary) + list(secondary):
            parsed = UUID(str(value))
            if parsed in seen:
                continue
            seen.add(parsed)
            merged.append(parsed)
        return merged

    async def get_interviewer(
        self,
        interviewer_id: UUID,
        include_sessions: bool = False
    ) -> Optional[OnboardingInterviewer]:
        """Get an interviewer by ID."""
        return await self.repository.get_interviewer_by_id(
            interviewer_id, include_sessions=include_sessions
        )

    async def get_interviewer_by_token(
        self,
        token: str
    ) -> Optional[OnboardingInterviewer]:
        """Get an active interviewer by its public token."""
        return await self.repository.get_interviewer_by_token(token)

    async def list_interviewers(
        self,
        organization_id: UUID,
        limit: int = 50
    ) -> List[OnboardingInterviewer]:
        """List all interviewers for an organization."""
        return await self.repository.get_interviewers_by_organization(
            organization_id, limit=limit
        )

    async def delete_interviewer(self, interviewer_id: UUID) -> bool:
        """Delete an interviewer and all its sessions."""
        result = await self.repository.delete_interviewer(interviewer_id)
        if result:
            await self.db_session.commit()
        return result
