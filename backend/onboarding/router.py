"""
Onboarding Interviewer API Router.

Handles all API endpoints for the link-based interviewer flow:
- Interviewer creation and management
- File upload URL generation
- Session listing and detail
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.interviewer_ingestion_batch_repository import InterviewerIngestionBatchRepository

from .schemas import (
    InterviewEntryResponse,
    CreateInterviewerRequest,
    UpdateInterviewerKnowledgeRequest,
    ReingestInterviewerRequest,
    RemoveInterviewerKnowledgeRequest,
    ResolveOpenQuestionsRequest,
    SourceRemovalPreviewResponse,
    ConsolidateInterviewersRequest,
    InterviewerResponse,
    InterviewerListResponse,
    InterviewerDetailResponse,
    InterviewerSessionListResponse,
    InterviewerSessionSummary,
    OnboardingStatusResponse,
    SessionDetailResponse,
    UploadUrlRequest,
    UploadUrlResponse,
    InterviewerAssetSummary,
)
from .services.interview_engine import AdaptiveInterviewEngine
from .services.interviewer_service import InterviewerService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/onboarding", tags=["Onboarding"])


# ========================================
# HELPER FUNCTIONS
# ========================================

def _user_has_org_access(user: UserResponse, organization_id: str) -> bool:
    """Check if user has access to organization."""
    org_str = str(organization_id)
    try:
        memberships = user.organizations or []
    except Exception:
        memberships = []
    for membership in memberships:
        if (membership or {}).get("organization_id") == org_str:
            return True
    return False


# ========================================
# INTERVIEWER ENDPOINTS (Link-based flow)
# ========================================

def _build_interview_link(token: str) -> str:
    """Build the full interview link from a token."""
    import os
    base_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
    return f"{base_url}/interview/{token}"


@router.post("/interviewers/upload-url", response_model=UploadUrlResponse)
async def request_interviewer_upload_url(
    request: UploadUrlRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """
    Request a signed upload URL for a file (PDF or video) to attach to a training session.

    The client uploads the file directly to the signed URL, then passes the
    storage_path when creating the interviewer.
    """
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No access to this organization"
        )

    from storage.service import StorageService
    storage = StorageService()

    # Map file_type to storage file_type
    if request.file_type == "video":
        storage_file_type = "temp_video"
    else:
        # PDFs use a temp path similar to videos
        storage_file_type = "temp_pdf"

    storage_path, upload_url = storage.generate_signed_upload_url(
        file_type=storage_file_type,
        organization_id=str(request.organization_id),
        filename=request.filename,
    )

    return UploadUrlResponse(
        storage_path=storage_path,
        upload_url=upload_url,
    )


@router.post("/interviewers", response_model=InterviewerResponse)
async def create_interviewer(
    request: CreateInterviewerRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """
    Create a new interviewer link.

    Creates or reuses the primary training workspace and starts processing in the background.
    """
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No access to this organization"
        )

    try:
        service = InterviewerService(db_session)
        interviewer = await service.start_create_interviewer_job(
            organization_id=request.organization_id,
            user_id=current_user.id,
            website_url=request.website_url,
            knowledge_base_url=request.knowledge_base_url,
            file_uploads=[f.model_dump() for f in request.file_uploads] if request.file_uploads else None,
            name=request.name,
            selected_video_ids=request.selected_video_ids,
            knowledge_asset_ids=request.knowledge_asset_ids,
        )

        # Get session count
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)

        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=getattr(interviewer, "reused_existing", False),
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error(f"Failed to create interviewer: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create interviewer: {str(e)}"
        )


@router.get("/interviewers", response_model=InterviewerListResponse)
async def list_interviewers(
    organization_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """List all interviewers for an organization."""
    if not _user_has_org_access(current_user, organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No access to this organization"
        )

    service = InterviewerService(db_session)
    interviewers = await service.list_interviewers(organization_id)
    repository = OnboardingRepository(db_session)

    results = []
    for interviewer in interviewers:
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        results.append(InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        ))

    return InterviewerListResponse(
        interviewers=results,
        total_count=len(results),
    )


@router.get("/interviewers/{interviewer_id}", response_model=InterviewerDetailResponse)
async def get_interviewer_detail(
    interviewer_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """Get detailed interviewer info including rubric metadata."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")

    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    repository = OnboardingRepository(db_session)
    session_count = await repository.get_session_count_by_interviewer(interviewer.id)

    rubric = interviewer.interview_rubric or {}
    total_topics = rubric.get("total_topics", 0)
    initial_confidence = rubric.get("initial_confidence", {})

    # Fetch org-level knowledge assets for this interviewer
    assets = []
    if interviewer.knowledge_asset_ids:
        asset_repo = KnowledgeAssetRepository(db_session)
        assets = await asset_repo.get_by_ids(
            interviewer.knowledge_asset_ids, interviewer.organization_id
        )
    batch_repo = InterviewerIngestionBatchRepository(db_session)
    batches = await batch_repo.list_by_interviewer(interviewer.id)
    profile = interviewer.knowledge_profile

    return InterviewerDetailResponse(
        id=interviewer.id,
        organization_id=interviewer.organization_id,
        token=interviewer.token,
        website_url=interviewer.website_url,
        knowledge_base_url=interviewer.knowledge_base_url,
        processing_status=interviewer.processing_status,
        processing_error=interviewer.processing_error,
        name=interviewer.name,
        description=interviewer.description,
        is_primary=interviewer.is_primary,
        is_active=interviewer.is_active,
        interview_link=_build_interview_link(interviewer.token),
        session_count=session_count,
        reused_existing=False,
        prompt_status=interviewer.prompt_status,
        last_prompt_profile_version=interviewer.last_prompt_profile_version,
        prompt_impact_summary=interviewer.prompt_impact_summary,
        created_at=interviewer.created_at,
        updated_at=interviewer.updated_at,
        total_topics=total_topics,
        initial_confidence=initial_confidence,
        assets=[
            InterviewerAssetSummary(
                id=a.id,
                asset_type=a.asset_type,
                filename=a.filename,
                url=a.url,
                processing_status=a.processing_status,
                processing_error=a.processing_error,
                created_at=a.created_at,
                processed_at=a.processed_at,
            )
            for a in assets
        ],
        selected_video_ids=[str(v) for v in (interviewer.selected_video_ids or [])],
        knowledge_asset_ids=[str(a) for a in (interviewer.knowledge_asset_ids or [])],
        config_generation_status=interviewer.config_generation_status,
        knowledge_profile=(
            {
                "version": profile.version,
                "confidence_by_area": profile.confidence_by_area or {},
                "open_questions": profile.open_questions or [],
                "confirmed_topic_summaries": (
                    (profile.knowledge_profile or {}).get("confirmed_topic_summaries", {})
                ),
            }
            if profile else None
        ),
        ingestion_batches=[
            {
                "id": batch.id,
                "status": batch.status,
                "trigger_type": batch.trigger_type,
                "knowledge_asset_ids": [str(asset_id) for asset_id in (batch.knowledge_asset_ids or [])],
                "base_profile_version": batch.base_profile_version,
                "merged_profile_version": batch.merged_profile_version,
                "prompt_impact": batch.prompt_impact,
                "created_at": batch.created_at,
            }
            for batch in batches
        ],
    )


@router.post("/interviewers/{interviewer_id}/knowledge", response_model=InterviewerResponse)
async def ingest_interviewer_knowledge(
    interviewer_id: UUID,
    request: UpdateInterviewerKnowledgeRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Attach new sources to an existing interviewer as a fresh background ingestion batch."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        interviewer = await service.start_ingest_new_knowledge_job(
            interviewer_id=interviewer_id,
            user_id=current_user.id,
            website_url=request.website_url,
            knowledge_base_url=request.knowledge_base_url,
            file_uploads=[f.model_dump() for f in request.file_uploads] if request.file_uploads else None,
            selected_video_ids=request.selected_video_ids,
            knowledge_asset_ids=request.knowledge_asset_ids,
        )
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to ingest interviewer knowledge: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to ingest interviewer knowledge: {exc}",
        )


@router.post("/interviewers/{interviewer_id}/knowledge-removal-preview", response_model=SourceRemovalPreviewResponse)
async def preview_interviewer_knowledge_removal(
    interviewer_id: UUID,
    request: RemoveInterviewerKnowledgeRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Preview the canonical impact of removing one or more training sources."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        preview = await service.preview_knowledge_removal(
            interviewer_id=interviewer_id,
            remove_website=request.remove_website,
            remove_knowledge_base=request.remove_knowledge_base,
            selected_video_ids=request.selected_video_ids,
            knowledge_asset_ids=request.knowledge_asset_ids,
        )
        return SourceRemovalPreviewResponse(**preview)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to preview interviewer knowledge removal: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to preview interviewer knowledge removal: {exc}",
        )


@router.post("/interviewers/{interviewer_id}/remove-knowledge", response_model=InterviewerResponse)
async def remove_interviewer_knowledge(
    interviewer_id: UUID,
    request: RemoveInterviewerKnowledgeRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Remove one or more sources from a training workspace and rebuild in the background."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        interviewer = await service.start_remove_knowledge_job(
            interviewer_id=interviewer_id,
            user_id=current_user.id,
            remove_website=request.remove_website,
            remove_knowledge_base=request.remove_knowledge_base,
            selected_video_ids=request.selected_video_ids,
            knowledge_asset_ids=request.knowledge_asset_ids,
        )
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to remove interviewer knowledge: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to remove interviewer knowledge: {exc}",
        )


@router.post("/interviewers/{interviewer_id}/reingest", response_model=InterviewerResponse)
async def reingest_interviewer(
    interviewer_id: UUID,
    request: ReingestInterviewerRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Re-run current interviewer sources and/or rebuild canonical knowledge history in the background."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        interviewer = await service.start_reingest_job(
            interviewer_id=interviewer_id,
            user_id=current_user.id,
            mode=request.mode,
        )
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error("Failed to reingest interviewer %s: %s", interviewer_id, exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reingest interviewer: {exc}",
        )


@router.post("/interviewers/{interviewer_id}/resolve-open-questions", response_model=InterviewerResponse)
async def resolve_interviewer_open_questions(
    interviewer_id: UUID,
    request: ResolveOpenQuestionsRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Resolve canonical open questions directly from the platform."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        from .services.knowledge_profile_service import KnowledgeProfileService

        profile_service = KnowledgeProfileService(db_session)
        await profile_service.resolve_open_questions(
            interviewer_id=interviewer_id,
            created_by_user_id=current_user.id,
            resolutions=[item.model_dump() for item in request.resolutions],
        )

        interviewer = await service.get_interviewer(interviewer_id)
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error(
            "Failed to resolve open questions for interviewer %s: %s",
            interviewer_id,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to resolve open questions: {exc}",
        )


@router.post("/interviewers/{interviewer_id}/consolidate", response_model=InterviewerResponse)
async def consolidate_interviewer_history(
    interviewer_id: UUID,
    request: ConsolidateInterviewersRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Consolidate legacy interviewer records into the target training workspace in the background."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        interviewer = await service.start_consolidation_job(
            target_interviewer_id=interviewer_id,
            source_interviewer_ids=request.source_interviewer_ids,
            user_id=current_user.id,
        )
        repository = OnboardingRepository(db_session)
        session_count = await repository.get_session_count_by_interviewer(interviewer.id)
        return InterviewerResponse(
            id=interviewer.id,
            organization_id=interviewer.organization_id,
            token=interviewer.token,
            website_url=interviewer.website_url,
            knowledge_base_url=interviewer.knowledge_base_url,
            processing_status=interviewer.processing_status,
            processing_error=interviewer.processing_error,
            name=interviewer.name,
            description=interviewer.description,
            is_primary=interviewer.is_primary,
            is_active=interviewer.is_active,
            interview_link=_build_interview_link(interviewer.token),
            session_count=session_count,
            reused_existing=False,
            prompt_status=interviewer.prompt_status,
            last_prompt_profile_version=interviewer.last_prompt_profile_version,
            prompt_impact_summary=interviewer.prompt_impact_summary,
            created_at=interviewer.created_at,
            updated_at=interviewer.updated_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        logger.error(
            "Failed to consolidate interviewer history for %s: %s",
            interviewer_id,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to consolidate interviewer history: {exc}",
        )


@router.get("/interviewers/{interviewer_id}/sessions", response_model=InterviewerSessionListResponse)
async def list_interviewer_sessions(
    interviewer_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """List all public interview sessions for an interviewer."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    repository = OnboardingRepository(db_session)
    sessions = await repository.get_sessions_by_interviewer(interviewer_id)

    results = []
    for s in sessions:
        confidence = s.field_confidence or {}
        overall = AdaptiveInterviewEngine.compute_overall_confidence(
            s.interview_rubric or {},
            confidence,
        )
        results.append(InterviewerSessionSummary(
            id=s.id,
            interviewee_name=s.interviewee_name,
            interviewee_email=s.interviewee_email,
            phase=s.phase,
            current_topic_index=s.current_topic_index or 0,
            total_topics=s.total_topics or 0,
            overall_confidence=overall,
            summary=s.summary,
            created_at=s.created_at,
            completed_at=s.completed_at,
        ))

    return InterviewerSessionListResponse(
        sessions=results,
        total_count=len(results),
    )


@router.get("/interviewers/{interviewer_id}/sessions/{session_id}", response_model=SessionDetailResponse)
async def get_interviewer_session_detail(
    interviewer_id: UUID,
    session_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """Get full session detail with transcript entries."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    repository = OnboardingRepository(db_session)
    session = await repository.get_session_by_id(session_id, include_entries=True)

    if not session or session.interviewer_id != interviewer.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    entries = [
        InterviewEntryResponse(
            id=e.id,
            session_id=e.session_id,
            speaker=e.speaker,
            content=e.content,
            topic_id=e.topic_id,
            question_type=e.question_type,
            sequence_number=e.sequence_number,
            created_at=e.created_at,
        )
        for e in sorted(session.entries, key=lambda x: x.sequence_number)
    ]

    return SessionDetailResponse(
        id=session.id,
        interviewer_id=session.interviewer_id,
        interviewee_name=session.interviewee_name,
        interviewee_email=session.interviewee_email,
        phase=session.phase,
        current_topic_index=session.current_topic_index or 0,
        total_topics=session.total_topics or 0,
        field_confidence=session.field_confidence or {},
        summary=session.summary,
        entries=entries,
        created_at=session.created_at,
        completed_at=session.completed_at,
    )


@router.delete(
    "/interviewers/{interviewer_id}/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_interviewer_session(
    interviewer_id: UUID,
    session_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """
    Delete a single interview session and all its entries.

    Safe to call on in-progress or incomplete sessions — the knowledge
    profile is only updated on explicit completion, so deleting a
    session that was never completed has no side-effects on the
    canonical knowledge.
    """
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    repository = OnboardingRepository(db_session)
    session = await repository.get_session_by_id(session_id)

    if not session or session.interviewer_id != interviewer.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    if session.phase == "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete a completed session — its knowledge has already been merged into the profile",
        )

    deleted = await repository.delete_session(session_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete session",
        )
    await db_session.commit()


@router.delete("/interviewers/{interviewer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_interviewer(
    interviewer_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session)
):
    """Delete an interviewer and all its sessions."""
    service = InterviewerService(db_session)
    interviewer = await service.get_interviewer(interviewer_id)

    if not interviewer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interviewer not found")
    if not _user_has_org_access(current_user, interviewer.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    await service.delete_interviewer(interviewer_id)


# ========================================
# ONBOARDING STATUS (SIDEBAR CHECKLIST)
# ========================================

@router.get(
    "/organizations/{organization_id}/status",
    response_model=OnboardingStatusResponse,
)
async def get_onboarding_status(
    organization_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
) -> OnboardingStatusResponse:
    """Return aggregated onboarding completion state for an organization.

    Each flag is a cheap existence check against the relevant data source —
    no accurate counts, just "has the org done this step at least once?"
    Powers the getting-started checklist in the left sidebar.
    """
    if not _user_has_org_access(current_user, organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No access to this organization",
        )

    from sqlalchemy import select
    from db.models.organization_knowledge_asset import OrganizationKnowledgeAsset
    from db.models.demo_recording_session import DemoRecordingSession
    from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
    from db.models.eval_dataset import EvalDataset
    from db.models.session_recording import SessionRecording

    async def _exists(stmt) -> bool:
        result = await db_session.execute(stmt.limit(1))
        return result.scalar() is not None

    knowledge_assets_uploaded = await _exists(
        select(OrganizationKnowledgeAsset.id).where(
            OrganizationKnowledgeAsset.organization_id == organization_id
        )
    )

    demo_studio_recorded = await _exists(
        select(DemoRecordingSession.id).where(
            DemoRecordingSession.organization_id == organization_id,
            DemoRecordingSession.status == "complete",
        )
    )

    interview_completed = await _exists(
        select(OnboardingInterviewerSession.id).where(
            OnboardingInterviewerSession.organization_id == organization_id,
            OnboardingInterviewerSession.completed_at.isnot(None),
        )
    )

    simulations_run = await _exists(
        select(EvalDataset.id).where(
            EvalDataset.organization_id == organization_id
        )
    )

    agent_conversation_run = await _exists(
        select(SessionRecording.id).where(
            SessionRecording.organization_id == organization_id
        )
    )

    flags = [
        knowledge_assets_uploaded,
        demo_studio_recorded,
        interview_completed,
        simulations_run,
        agent_conversation_run,
    ]
    total_completed = sum(1 for f in flags if f)

    return OnboardingStatusResponse(
        knowledge_assets_uploaded=knowledge_assets_uploaded,
        demo_studio_recorded=demo_studio_recorded,
        interview_completed=interview_completed,
        simulations_run=simulations_run,
        agent_conversation_run=agent_conversation_run,
        total_completed=total_completed,
        total_steps=5,
        all_complete=total_completed == 5,
    )
