"""
Knowledge Asset API Router.

Handles CRUD and processing for org-level knowledge assets.
"""

import asyncio
import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.postgres.postgres_session import get_postgres_session
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.organization_documentation_source_repository import OrganizationDocumentationSourceRepository

from .schemas import (
    UploadUrlRequest,
    UploadUrlResponse,
    CreateFileAssetRequest,
    CreateUrlAssetRequest,
    CreateBatchFileAssetRequest,
    UpdateAssetRequest,
    RefreshAssetRequest,
    KnowledgeAssetResponse,
    KnowledgeAssetListResponse,
)
from .service import KnowledgeAssetService
from .documentation_source_sync_service import crawl_and_sync_documentation_source

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/knowledge-assets", tags=["Knowledge Assets"])

_STORAGE_FILE_TYPES = {
    "pdf": "knowledge_asset_pdf",
    "video": "knowledge_asset_video",
    "markdown": "knowledge_asset_text",
    "text": "knowledge_asset_text",
}


def _documentation_page_count_for_asset(asset) -> int | None:
    extracted_content = getattr(asset, "extracted_content", None) or {}
    if isinstance(extracted_content, dict):
        coverage_stats = extracted_content.get("coverage_stats") or {}
        for key in ("total_pages_succeeded", "total_pages_crawled", "total_pages_discovered"):
            value = coverage_stats.get(key)
            if isinstance(value, int):
                return value

        page_inventory = extracted_content.get("page_inventory")
        if isinstance(page_inventory, list):
            return len(page_inventory)

    documentation_source = getattr(asset, "documentation_source", None)
    total_pages_crawled = getattr(documentation_source, "total_pages_crawled", None)
    return total_pages_crawled if isinstance(total_pages_crawled, int) else None


def _documentation_pages_for_asset(asset) -> list[dict] | None:
    extracted_content = getattr(asset, "extracted_content", None) or {}
    if not isinstance(extracted_content, dict):
        return None

    page_inventory = extracted_content.get("page_inventory")
    if not isinstance(page_inventory, list):
        return None

    pages: list[dict] = []
    for page in page_inventory:
        if not isinstance(page, dict):
            continue
        pages.append(
            {
                "path": page.get("path"),
                "title": page.get("title"),
                "category": page.get("category"),
                "page_type": page.get("page_type"),
                "word_count": page.get("word_count"),
                "importance_score": page.get("importance_score"),
            }
        )
    return pages


def _serialize_asset_response(asset, *, include_documentation_pages: bool = False) -> KnowledgeAssetResponse:
    payload = {
        "id": asset.id,
        "organization_id": asset.organization_id,
        "documentation_source_id": getattr(asset, "documentation_source_id", None),
        "documentation_page_count": _documentation_page_count_for_asset(asset),
        "documentation_crawl_status": getattr(getattr(asset, "documentation_source", None), "crawl_status", None),
        "documentation_crawl_error_message": getattr(
            getattr(asset, "documentation_source", None),
            "crawl_error_message",
            None,
        ),
        "documentation_last_crawled_at": getattr(
            getattr(asset, "documentation_source", None),
            "last_crawled_at",
            None,
        ),
        "asset_type": asset.asset_type,
        "title": asset.title,
        "filename": asset.filename,
        "url": asset.url,
        "url_type": asset.url_type,
        "file_size_bytes": asset.file_size_bytes,
        "summary": asset.summary,
        "processing_status": asset.processing_status,
        "processing_error": asset.processing_error,
        "facets": asset.facets,
        "created_at": asset.created_at,
        "updated_at": asset.updated_at,
        "processed_at": asset.processed_at,
    }
    if include_documentation_pages:
        payload["documentation_pages"] = _documentation_pages_for_asset(asset)
    return KnowledgeAssetResponse.model_validate(payload)


def _user_has_org_access(user: UserResponse, organization_id) -> bool:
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


@router.post("/upload-url", response_model=UploadUrlResponse)
async def request_upload_url(
    request: UploadUrlRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Request a signed upload URL for a knowledge asset file."""
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    from storage.service import StorageService
    storage = StorageService()

    # Use a permanent path (not temp) — org knowledge assets persist
    storage_file_type = _STORAGE_FILE_TYPES[request.file_type]

    # Generate path under knowledge_assets/{org_id}/
    storage_path, upload_url = storage.generate_signed_upload_url(
        file_type=storage_file_type,
        organization_id=str(request.organization_id),
        filename=request.filename,
    )

    return UploadUrlResponse(storage_path=storage_path, upload_url=upload_url)


@router.post("", response_model=KnowledgeAssetResponse, status_code=status.HTTP_201_CREATED)
async def create_file_asset(
    request: CreateFileAssetRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Create a file-based knowledge asset and trigger processing.

    When the KNOWLEDGE_ASSET_EXTRACTION_USE_STEP_FUNCTIONS feature flag is
    enabled (staging/dev), returns the asset record immediately with
    'processing' status and delegates extraction to Step Functions (or a
    background task as fallback).

    When the flag is disabled (production), preserves the original
    synchronous behavior: blocks until extraction completes and returns
    the fully processed asset.
    """
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    try:
        from knowledge.knowledge_asset_step_functions_client import (
            KNOWLEDGE_ASSET_SFN_ENABLED,
            start_knowledge_asset_extraction,
        )

        # Verify the file actually exists in storage before creating the
        # DB record and kicking off extraction.  This catches uploads that
        # silently failed or timed out on the client side.
        from storage.service import StorageService
        storage = StorageService()
        try:
            storage.get_file_info(request.storage_path)
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"File not found in storage at path: {request.storage_path}. "
                    "The upload may have failed or timed out — please re-upload the file."
                ),
            )

        service = KnowledgeAssetService(db_session)

        if KNOWLEDGE_ASSET_SFN_ENABLED:
            # Async path: create record and return immediately
            asset = await service.create_asset_record(
                organization_id=request.organization_id,
                user_id=current_user.id,
                storage_path=request.storage_path,
                filename=request.filename,
                file_type=request.file_type,
                title=request.title,
                file_size_bytes=request.file_size_bytes,
            )

            # Start a Step Functions execution for this asset
            try:
                await asyncio.to_thread(
                    start_knowledge_asset_extraction,
                    organization_id=str(request.organization_id),
                    user_id=str(current_user.id),
                    knowledge_asset_ids=[str(asset.id)],
                )
            except Exception as sfn_err:
                logger.error("Failed to start SFN for asset %s, falling back to inline: %s", asset.id, sfn_err)
                background_tasks.add_task(
                    _process_asset_inline,
                    asset_id=asset.id,
                    organization_id=request.organization_id,
                )

            return KnowledgeAssetResponse.model_validate(asset)
        else:
            # Synchronous path (production): block until extraction completes
            asset = await service.upload_and_process_file(
                organization_id=request.organization_id,
                user_id=current_user.id,
                storage_path=request.storage_path,
                filename=request.filename,
                file_type=request.file_type,
                title=request.title,
                file_size_bytes=request.file_size_bytes,
            )
            return KnowledgeAssetResponse.model_validate(asset)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create file asset: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/batch", response_model=list[KnowledgeAssetResponse], status_code=status.HTTP_201_CREATED)
async def create_batch_file_assets(
    request: CreateBatchFileAssetRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Create multiple file-based knowledge assets and trigger parallel processing.

    More efficient than N individual requests — starts a single Step Functions
    execution for all assets when SFN is enabled.
    """
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    # Pre-flight: verify every file exists in storage before creating any
    # DB records.  This prevents orphan "processing" rows when uploads
    # silently failed or timed out on the client side.
    from storage.service import StorageService
    storage = StorageService()
    missing_files: list[str] = []
    for item in request.files:
        try:
            storage.get_file_info(item.storage_path)
        except Exception:
            missing_files.append(item.filename or item.storage_path)

    if missing_files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"The following files were not found in storage (upload may have "
                f"failed or timed out): {', '.join(missing_files)}. "
                "Please re-upload and try again."
            ),
        )

    service = KnowledgeAssetService(db_session)
    # Eagerly serialize responses and extract IDs as plain Python values so
    # they survive a later db_session.rollback() (which expires ORM objects
    # in the identity map, causing MissingGreenlet on attribute access).
    created_responses: list[KnowledgeAssetResponse] = []
    created_asset_ids: list[UUID] = []
    creation_errors = []

    for item in request.files:
        try:
            asset = await service.create_asset_record(
                organization_id=request.organization_id,
                user_id=current_user.id,
                storage_path=item.storage_path,
                filename=item.filename,
                file_type=item.file_type,
                title=item.title,
                file_size_bytes=item.file_size_bytes,
            )
            created_responses.append(KnowledgeAssetResponse.model_validate(asset))
            created_asset_ids.append(asset.id)
        except Exception as e:
            logger.error("Failed to create asset record for %s: %s", item.filename, e, exc_info=True)
            creation_errors.append(f"{item.filename}: {e}")
            await db_session.rollback()

    # Schedule processing for all successfully created assets so none are orphaned.
    if created_asset_ids:
        asset_id_strs = [str(aid) for aid in created_asset_ids]

        from knowledge.knowledge_asset_step_functions_client import (
            KNOWLEDGE_ASSET_SFN_ENABLED,
            start_knowledge_asset_extraction,
        )

        if KNOWLEDGE_ASSET_SFN_ENABLED:
            try:
                await asyncio.to_thread(
                    start_knowledge_asset_extraction,
                    organization_id=str(request.organization_id),
                    user_id=str(current_user.id),
                    knowledge_asset_ids=asset_id_strs,
                )
            except Exception as sfn_err:
                logger.error("Failed to start SFN for batch, falling back to inline: %s", sfn_err)
                for aid in created_asset_ids:
                    background_tasks.add_task(
                        _process_asset_inline,
                        asset_id=aid,
                        organization_id=request.organization_id,
                    )
        else:
            for aid in created_asset_ids:
                background_tasks.add_task(
                    _process_asset_inline,
                    asset_id=aid,
                    organization_id=request.organization_id,
                )

    if creation_errors and not created_responses:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"All asset records failed to create: {'; '.join(creation_errors)}",
        )

    return created_responses


@router.post("/url", response_model=KnowledgeAssetResponse, status_code=status.HTTP_201_CREATED)
async def create_url_asset(
    request: CreateUrlAssetRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Create a URL-based knowledge asset and trigger processing."""
    if not _user_has_org_access(current_user, request.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    try:
        service = KnowledgeAssetService(db_session)

        if request.url_type == "landing_page":
            asset = await service.add_url_asset(
                organization_id=request.organization_id,
                user_id=current_user.id,
                url=request.url,
                title=request.title,
            )
            return _serialize_asset_response(asset)
        else:
            source, should_schedule_crawl = await _get_or_create_documentation_source(
                organization_id=request.organization_id,
                url=request.url,
                title=request.title or request.url,
                db_session=db_session,
            )
            asset = await service.add_documentation_url_asset(
                organization_id=request.organization_id,
                user_id=current_user.id,
                url=request.url,
                title=request.title,
                documentation_source_id=source.id,
            )
            if should_schedule_crawl:
                background_tasks.add_task(
                    crawl_and_sync_documentation_source,
                    documentation_source_id=source.id,
                    target_asset_ids=[asset.id],
                )
            return KnowledgeAssetResponse.model_validate(asset)
    except Exception as e:
        logger.error(f"Failed to create URL asset: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("", response_model=KnowledgeAssetListResponse)
async def list_assets(
    organization_id: UUID,
    limit: int = 100,
    offset: int = 0,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """List knowledge assets for an organization with pagination."""
    if not _user_has_org_access(current_user, organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    repo = KnowledgeAssetRepository(db_session)
    assets = await repo.list_by_organization(organization_id, limit=limit, offset=offset)
    total = await repo.count_by_organization(organization_id)

    return KnowledgeAssetListResponse(
        assets=[_serialize_asset_response(a) for a in assets],
        total_count=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{asset_id}", response_model=KnowledgeAssetResponse)
async def get_asset(
    asset_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Get a single knowledge asset."""
    repo = KnowledgeAssetRepository(db_session)
    asset = await repo.get_by_id(asset_id)

    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")
    if not _user_has_org_access(current_user, asset.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    return _serialize_asset_response(asset, include_documentation_pages=True)


@router.patch("/{asset_id}", response_model=KnowledgeAssetResponse)
async def update_asset(
    asset_id: UUID,
    request: UpdateAssetRequest,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Update asset title or summary."""
    repo = KnowledgeAssetRepository(db_session)
    asset = await repo.get_by_id(asset_id)

    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")
    if not _user_has_org_access(current_user, asset.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    updates = request.model_dump(exclude_unset=True)
    if not updates:
        return _serialize_asset_response(asset)

    asset = await repo.update_asset(asset_id, **updates)
    await db_session.commit()
    return _serialize_asset_response(asset)


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(
    asset_id: UUID,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Delete a knowledge asset and its storage file."""
    repo = KnowledgeAssetRepository(db_session)
    asset = await repo.get_by_id(asset_id)

    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")
    if not _user_has_org_access(current_user, asset.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    onboarding_repo = OnboardingRepository(db_session)
    attached_interviewers = await onboarding_repo.get_active_interviewers_using_knowledge_asset(
        asset.organization_id,
        asset.id,
    )
    if attached_interviewers:
        target = next((item for item in attached_interviewers if item.is_primary), attached_interviewers[0])
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "attached_to_training",
                "message": "This source is attached to an active training workspace.",
                "interviewer_id": str(target.id),
                "interviewer_name": target.name,
                "is_primary": bool(target.is_primary),
            },
        )

    service = KnowledgeAssetService(db_session)
    await service.delete_asset(asset_id)


@router.post("/{asset_id}/refresh", response_model=KnowledgeAssetResponse)
async def refresh_asset(
    asset_id: UUID,
    background_tasks: BackgroundTasks,
    request: RefreshAssetRequest | None = None,
    current_user: UserResponse = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    """Re-process a URL asset to refresh its content."""
    repo = KnowledgeAssetRepository(db_session)
    asset = await repo.get_by_id(asset_id)

    if not asset:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")
    if not _user_has_org_access(current_user, asset.organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No access")

    try:
        refresh_mode = request.mode if request else "refresh"

        if asset.url_type == "documentation":
            if not asset.documentation_source_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Documentation asset is missing documentation_source_id",
                )

            source_repo = OrganizationDocumentationSourceRepository(db_session)
            source = await source_repo.get_by_id(asset.documentation_source_id)
            if not source:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Linked documentation source not found",
                )

            await repo.update_asset(
                asset.id,
                processing_status="processing",
                processing_error=None,
            )
            await db_session.commit()

            if source.crawl_status != "crawling":
                background_tasks.add_task(
                    crawl_and_sync_documentation_source,
                    documentation_source_id=source.id,
                    force_full_recrawl=refresh_mode == "full_recrawl",
                    target_asset_ids=[asset.id],
                )

            refreshed_asset = await repo.get_by_id(asset.id)
            return _serialize_asset_response(refreshed_asset, include_documentation_pages=True)

        if refresh_mode == "full_recrawl":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Full recrawl is only supported for documentation assets",
            )

        service = KnowledgeAssetService(db_session)
        asset = await service.refresh_asset(asset_id)
        return _serialize_asset_response(asset)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to refresh asset: {e}", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


# ─── Background tasks ────────────────────────────────────────────────────────

async def _process_asset_inline(
    asset_id: UUID,
    organization_id: UUID,
):
    """Background task: process a single knowledge asset inline (fallback when SFN is disabled)."""
    try:
        async with get_postgres_session() as db:
            service = KnowledgeAssetService(db)
            await service.process_asset_by_id(asset_id)
    except Exception as e:
        logger.error(f"Background inline processing failed for asset {asset_id}: {e}", exc_info=True)
        try:
            async with get_postgres_session() as db:
                repo = KnowledgeAssetRepository(db)
                await repo.update_asset(asset_id, processing_status='failed', processing_error=str(e))
                await db.commit()
        except Exception:
            logger.error("Failed to update asset status after inline processing error", exc_info=True)


async def _get_or_create_documentation_source(
    *,
    organization_id: UUID,
    url: str,
    title: str,
    db_session: AsyncSession,
) -> tuple[object, bool]:
    """Load or create the documentation source and return whether a crawl should be scheduled."""
    source_repo = OrganizationDocumentationSourceRepository(db_session)
    existing = await source_repo.get_by_base_url(organization_id, url)
    if existing:
        return existing, existing.crawl_status != "crawling"

    source = await source_repo.create_source(
        organization_id=organization_id,
        base_url=url,
        source_name=title,
    )
    return source, True
