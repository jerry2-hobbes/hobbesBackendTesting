"""
API router for presentation upload and management.

Provides endpoints for uploading PowerPoint presentations and retrieving deck information.
"""
import logging
import os
import asyncio
from typing import Dict, Any, List, Optional
from tempfile import SpooledTemporaryFile
from uuid import UUID

from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Body, Depends, BackgroundTasks
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.datastructures import UploadFile as StarletteUploadFile

from common.error_utils import describe_exception
from voice_pipeline.services.presentation.presentation_service import PresentationService
from voice_pipeline.core.models import (
    MAX_SLIDES_PER_DECK,
    PresentationDeck,
    PresentationSlide,
)
from storage.service import StorageService
from db.postgres.postgres_session import get_postgres_session
from db.repositories.presentation_repository import PresentationRepository
from db.models.presentation import PresentationSlide as DBPresentationSlide
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse
from voice_pipeline.content_variants import normalize_playlist_group

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/presentations", tags=["presentations"])

PROMPT_SYNC_TIMEOUT_SECONDS = 15.0
PROMPT_SYNC_RETRY_TIMEOUT_SECONDS = 30.0
NEW_UPLOAD_DECK_ACTIVE = False
NEW_UPLOAD_SLIDES_ACTIVE = False
SLIDE_STATUS_ACTIVE = "active"
SLIDE_STATUS_PENDING = "pending"
SLIDE_STATUS_LIBRARY = "library_only"
SLIDE_STATUS_IGNORED = "ignored"
SLIDE_CATALOG_STATUSES = {
    SLIDE_STATUS_ACTIVE,
    SLIDE_STATUS_PENDING,
    SLIDE_STATUS_LIBRARY,
    SLIDE_STATUS_IGNORED,
}


async def _sync_org_prompt_snapshot(organization_id: UUID) -> None:
    """Best-effort refresh of org-specific Langfuse prompt snapshot.

    Uses *runtime_sections_only=True* so that only the runtime-appended
    sections (presentation deck, video segments, documentation catalog) are
    rebuilt while all other existing prompt fields are preserved.
    """
    try:
        from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id
        synced = await asyncio.wait_for(
            sync_sales_agent_prompt_snapshot_for_org_id(
                organization_id, runtime_sections_only=True,
            ),
            timeout=PROMPT_SYNC_TIMEOUT_SECONDS,
        )
        if not synced:
            logger.warning(
                "[PRESENTATIONS_API] Org prompt snapshot sync returned false for org %s",
                organization_id,
            )
            return
    except asyncio.TimeoutError:
        logger.warning(
            "[PRESENTATIONS_API] Org prompt snapshot sync timed out for org %s after %.1fs; retrying once",
            organization_id,
            PROMPT_SYNC_TIMEOUT_SECONDS,
        )
        try:
            from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id
            synced = await asyncio.wait_for(
                sync_sales_agent_prompt_snapshot_for_org_id(
                    organization_id, runtime_sections_only=True,
                ),
                timeout=PROMPT_SYNC_RETRY_TIMEOUT_SECONDS,
            )
            if not synced:
                logger.warning(
                    "[PRESENTATIONS_API] Org prompt snapshot retry returned false for org %s",
                    organization_id,
                )
        except Exception as retry_error:
            logger.warning(
                "[PRESENTATIONS_API] Org prompt snapshot retry failed for org %s: %s",
                organization_id,
                describe_exception(retry_error),
                exc_info=True,
            )
    except Exception as e:
        logger.warning(
            "[PRESENTATIONS_API] Failed to refresh org prompt snapshot for org %s: %s",
            organization_id,
            describe_exception(e),
            exc_info=True,
        )


# Request/Response Models

class UpdateSlideRequest(BaseModel):
    """Request body for updating a presentation slide."""
    title: Optional[str] = None
    content_summary: Optional[str] = None
    key_points: Optional[List[str]] = None
    visual_description: Optional[str] = None
    topics: Optional[List[str]] = None
    use_case: Optional[str] = None
    is_active: Optional[bool] = None
    catalog_status: Optional[str] = None
    playlist_group: Optional[str] = None


class SlideCatalogUpdateInput(BaseModel):
    """A single staged slide catalog update."""

    slide_id: str
    is_active: Optional[bool] = None
    catalog_status: Optional[str] = None
    target_playlist_group: Optional[str] = None


class BatchSlideCatalogUpdateRequest(BaseModel):
    """Apply mixed slide catalog changes in one prompt snapshot sync."""

    organization_id: str
    updates: List[SlideCatalogUpdateInput]


class BatchSlideCatalogUpdateResponse(BaseModel):
    """Bulk slide catalog update result."""

    updated: int
    failed: int
    catalog_changed: bool
    results: List[Dict[str, Any]]


class BulkDeleteSlidesRequest(BaseModel):
    """Delete multiple slides from one organization."""

    slide_ids: List[str]


class BulkDeleteSlidesResponse(BaseModel):
    """Bulk slide deletion result."""

    deleted: int
    failed: int
    catalog_changed: bool
    results: List[Dict[str, Any]]


class UpdateDeckRequest(BaseModel):
    """Request body for updating a presentation deck."""
    title: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None


def _build_truncation_warning(total_slides: int) -> Optional[Dict[str, Any]]:
    """Build a truncation warning payload when a deck exceeds the slide cap.

    Returns ``None`` when the deck is at or below the cap, or when the slide
    count is not yet known (``total_slides <= 0``), so callers can treat the
    absence of a warning as "no action needed".
    """
    if total_slides is None or total_slides <= MAX_SLIDES_PER_DECK:
        return None

    dropped = total_slides - MAX_SLIDES_PER_DECK
    return {
        "exceeds_cap": True,
        "cap": MAX_SLIDES_PER_DECK,
        "total_slides": total_slides,
        "message": (
            f"This deck has {total_slides} slides. "
            f"Only the first {MAX_SLIDES_PER_DECK} will be used in agent prompts "
            f"({dropped} slide{'s' if dropped != 1 else ''} dropped)."
        ),
    }


def _serialize_deck(deck) -> Dict[str, Any]:
    """Serialize a PresentationDeck ORM row into a response payload."""
    return {
        "deck_id": str(deck.id),
        "organization_id": str(deck.organization_id),
        "filename": deck.filename,
        "title": deck.title,
        "description": deck.description,
        "total_slides": deck.total_slides,
        "storage_path": deck.storage_path,
        "is_active": deck.is_active,
        "created_at": deck.created_at.isoformat() if deck.created_at else None,
        "updated_at": deck.updated_at.isoformat() if deck.updated_at else None,
        "truncation_warning": _build_truncation_warning(deck.total_slides or 0),
    }


def _normalize_slide_catalog_status(status: Optional[str]) -> str:
    """Normalize and validate a slide lifecycle status."""
    normalized = (status or "").strip().lower()
    if normalized not in SLIDE_CATALOG_STATUSES:
        raise ValueError(
            "Invalid slide catalog_status. Expected active, pending, library_only, or ignored"
        )
    return normalized


def _resolve_slide_catalog_status(slide) -> str:
    """Resolve a slide lifecycle status with compatibility for old rows."""
    raw_status = getattr(slide, "catalog_status", None)
    if raw_status in SLIDE_CATALOG_STATUSES:
        return raw_status
    return SLIDE_STATUS_ACTIVE if bool(getattr(slide, "is_active", False)) else SLIDE_STATUS_LIBRARY


def _slide_is_prompt_facing(slide) -> bool:
    """Whether a slide is currently prompt-facing."""
    deck = getattr(slide, "deck", None)
    deck_active = bool(getattr(deck, "is_active", True))
    return deck_active and _resolve_slide_catalog_status(slide) == SLIDE_STATUS_ACTIVE


def _set_slide_catalog_status(slide, status: str) -> None:
    """Set lifecycle status and mirror legacy is_active."""
    normalized = _normalize_slide_catalog_status(status)
    slide.catalog_status = normalized
    slide.is_active = normalized == SLIDE_STATUS_ACTIVE


def _serialize_slide(slide) -> Dict[str, Any]:
    """Serialize a PresentationSlide ORM row into a response payload."""
    catalog_status = _resolve_slide_catalog_status(slide)
    return {
        "slide_id": str(slide.id),
        "id": str(slide.id),
        "deck_id": str(slide.deck_id),
        "slide_number": slide.slide_number,
        "title": slide.title,
        "content_summary": slide.content_summary,
        "key_points": slide.key_points or [],
        "visual_description": slide.visual_description,
        "topics": slide.topics or [],
        "use_case": slide.use_case,
        "image_url": slide.image_url,
        "is_active": catalog_status == SLIDE_STATUS_ACTIVE,
        "catalog_status": catalog_status,
        "playlist_group": getattr(slide, "playlist_group", None),
        "created_at": slide.created_at.isoformat() if slide.created_at else None,
    }


def _get_presentation_service() -> PresentationService:
    """Get presentation service instance."""
    gemini_api_key = os.getenv("GEMINI_API_KEY")
    if not gemini_api_key:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY not configured"
        )

    storage_service = StorageService()
    return PresentationService(
        storage_service=storage_service,
        gemini_api_key=gemini_api_key
    )


def _build_new_deck_slide_rows(
    deck_id: UUID,
    slides: List[PresentationSlide],
) -> List[Dict[str, Any]]:
    """Build DB rows for newly uploaded deck slides.

    New deck uploads land in Staged so users can review them in Agent Assets.
    """
    return [
        {
            "deck_id": deck_id,
            "slide_number": slide.slide_number,
            "image_url": slide.image_url,
            "title": slide.title,
            "content_summary": slide.content_summary,
            "key_points": slide.key_points,
            "visual_description": slide.visual_description,
            "topics": slide.topics,
            "use_case": slide.use_case,
            "is_active": NEW_UPLOAD_SLIDES_ACTIVE,
            "catalog_status": SLIDE_STATUS_PENDING,
        }
        for slide in slides
    ]


async def _background_process_presentation(
    contents: bytes,
    filename: str,
    organization_id: str,
    title: Optional[str],
    description: Optional[str],
    deck_id: UUID,
    storage_path: str,
) -> None:
    """Background task to process slides and save metadata."""
    try:
        presentation_service = _get_presentation_service()

        temp_file = SpooledTemporaryFile()
        temp_file.write(contents)
        temp_file.seek(0)
        upload_file = StarletteUploadFile(filename=filename, file=temp_file)

        deck, slides = await presentation_service.process_presentation(
            file=upload_file,
            organization_id=organization_id,
            title=title,
            description=description,
            storage_path_override=storage_path,
            deck_id_override=deck_id,
        )

        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            db_deck = await presentation_repo.get_by_id(deck_id)
            if not db_deck:
                logger.error("[PRESENTATIONS_API] Deck %s missing during background processing", deck_id)
                return

            db_deck.title = deck.title
            db_deck.description = deck.description
            db_deck.total_slides = deck.total_slides
            db_deck.storage_path = deck.storage_path

            slides_data = _build_new_deck_slide_rows(deck_id, slides)

            await presentation_repo.create_slides_bulk(slides_data)
            await db_session.commit()
            await _sync_org_prompt_snapshot(db_deck.organization_id)

            logger.info(
                "[PRESENTATIONS_API] Background processing complete: deck=%s slides=%d",
                deck_id,
                len(slides),
            )
    except Exception as e:
        logger.error("[PRESENTATIONS_API] Background processing failed: %s", str(e), exc_info=True)


@router.post("/upload")
async def upload_presentation(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="PowerPoint (.pptx) or PDF (.pdf) file"),
    organization_id: str = Form(..., description="Organization identifier"),
    title: str = Form(default=None, description="Presentation title (auto-detected if not provided)"),
    description: str = Form(default=None, description="Presentation description"),
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Upload and process a PowerPoint or PDF presentation.

    This endpoint:
    1. Accepts a .pptx or .pdf file
    2. Converts PPTX to PDF (if needed) and extracts slide images
    3. Analyzes each slide with Gemini Vision
    4. Uploads slide images to Supabase Storage
    5. Returns structured deck and slide data

    Returns:
        {
            "deck": {
                "deck_id": "uuid",
                "organization_id": "string",
                "filename": "string",
                "title": "string",
                "description": "string",
                "total_slides": int,
                "storage_path": "string"
            },
            "slides": [
                {
                    "slide_id": "uuid",
                    "slide_number": int,
                    "title": "string",
                    "content_summary": "string",
                    "key_points": ["string"],
                    "visual_description": "string",
                    "topics": ["string"],
                    "use_case": "string",
                    "image_url": "string"
                }
            ]
        }
    """
    logger.info(
        "[PRESENTATIONS_API] Upload request: org=%s, filename=%s",
        organization_id,
        file.filename
    )

    ensure_user_org_access(current_user, organization_id)

    # Validate file type
    if not (file.filename.endswith('.pptx') or file.filename.endswith('.pdf')):
        raise HTTPException(
            status_code=400,
            detail="Only .pptx and .pdf files are supported"
        )

    try:
        contents = await file.read()
        is_pdf = file.filename.lower().endswith(".pdf")

        presentation_service = _get_presentation_service()
        storage_path = await presentation_service._upload_file_contents(
            contents,
            file.filename,
            organization_id,
            is_pdf=is_pdf
        )

        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            db_deck = await presentation_repo.create_deck(
                organization_id=UUID(organization_id),
                filename=file.filename,
                title=title or file.filename,
                total_slides=0,
                storage_path=storage_path,
                description=description,
                is_active=NEW_UPLOAD_DECK_ACTIVE,
            )
            await db_session.commit()

            # Build the response inside the session so all ORM attribute
            # access happens before the session closes (matches the convention
            # used by activate_deck/deactivate_deck/get_deck/list_decks).
            # truncation_warning is null at upload time (total_slides=0) and
            # gets populated on subsequent list/get responses once background
            # processing fills in total_slides — it lives inside ``deck`` so
            # the response shape is uniform across every presentation endpoint.
            response_payload = {
                "deck": _serialize_deck(db_deck),
                "slides": [],
                "status": "processing",
            }

        background_tasks.add_task(
            _background_process_presentation,
            contents,
            file.filename,
            organization_id,
            title,
            description,
            db_deck.id,
            storage_path
        )

        return response_payload

    except HTTPException:
        raise

    except Exception as e:
        logger.error(
            "[PRESENTATIONS_API] ✗ Upload failed: %s",
            str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to process presentation: {str(e)}"
        )


@router.get("/{organization_id}/decks")
async def list_organization_decks(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """List every presentation deck (active and inactive) for an organization.

    Decks are returned in ``created_at`` ascending order. Slides are not
    hydrated here; use ``GET /{organization_id}/deck`` or a per-deck endpoint
    to fetch slide content.
    """
    ensure_user_org_access(current_user, organization_id)

    try:
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid organization_id format",
        )

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            decks = await presentation_repo.get_all_decks_for_organization(
                organization_id=org_uuid,
                include_slides=False,
            )

            response_payload = {
                "decks": [_serialize_deck(deck) for deck in decks],
                "active_count": sum(1 for deck in decks if deck.is_active),
                "total_count": len(decks),
            }

        return response_payload

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to list decks for org %s: %s",
            organization_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to list presentation decks",
        )


@router.post("/decks/{deck_id}/activate")
async def activate_deck(
    deck_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Mark the specified deck as active.

    Sibling decks are untouched — multiple decks can be active for the same
    organization. Idempotent: returns 200 even when the deck is already
    active.
    """
    try:
        deck_uuid = UUID(deck_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid deck_id format")

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            existing = await presentation_repo.get_by_id(deck_uuid)
            if not existing:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found",
                )
            ensure_user_org_access(current_user, str(existing.organization_id))

            updated = await presentation_repo.activate_deck(
                deck_id=deck_uuid,
                organization_id=existing.organization_id,
            )
            if not updated:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found",
                )

            await db_session.commit()
            await _sync_org_prompt_snapshot(existing.organization_id)

            org_id_str = str(existing.organization_id)
            response_payload = _serialize_deck(updated)

        logger.info(
            "[PRESENTATIONS_API] ✓ Activated deck %s (org=%s)",
            deck_id,
            org_id_str,
        )
        return response_payload

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to activate deck %s: %s",
            deck_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to activate deck",
        )


@router.post("/decks/{deck_id}/deactivate")
async def deactivate_deck(
    deck_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Mark the specified deck as inactive.

    Sibling decks are untouched. Idempotent: returns 200 even when the deck
    is already inactive.
    """
    try:
        deck_uuid = UUID(deck_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid deck_id format")

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            existing = await presentation_repo.get_by_id(deck_uuid)
            if not existing:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found",
                )
            ensure_user_org_access(current_user, str(existing.organization_id))

            updated = await presentation_repo.deactivate_deck(
                deck_id=deck_uuid,
                organization_id=existing.organization_id,
            )
            if not updated:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found",
                )

            await db_session.commit()
            await _sync_org_prompt_snapshot(existing.organization_id)

            org_id_str = str(existing.organization_id)
            response_payload = _serialize_deck(updated)

        logger.info(
            "[PRESENTATIONS_API] ✓ Deactivated deck %s (org=%s)",
            deck_id,
            org_id_str,
        )
        return response_payload

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to deactivate deck %s: %s",
            deck_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to deactivate deck",
        )


@router.get("/decks/{deck_id}")
async def get_deck(
    deck_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Get a specific presentation deck (with its slides) by id.

    Authorization is derived from ``deck.organization_id`` on the row itself,
    so callers cannot request a deck belonging to another org. Returns the
    same shape as ``GET /{organization_id}/deck`` so existing frontend types
    are reusable.
    """
    try:
        deck_uuid = UUID(deck_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid deck_id format")

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)
            deck = await presentation_repo.get_by_id(deck_uuid)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found",
                )
            ensure_user_org_access(current_user, str(deck.organization_id))

            slides = await presentation_repo.get_slides_for_deck(
                deck_id=deck_uuid,
                order_by_slide_number=True,
            )

            org_id_str = str(deck.organization_id)
            slide_count = len(slides)
            response_payload = {
                "deck": _serialize_deck(deck),
                "slides": [_serialize_slide(slide) for slide in slides],
            }

        logger.info(
            "[PRESENTATIONS_API] Fetched deck %s (%d slides, org=%s)",
            deck_id,
            slide_count,
            org_id_str,
        )

        return response_payload

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to fetch deck %s: %s",
            deck_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch presentation deck",
        )


@router.get("/{organization_id}/deck")
async def get_organization_deck(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Get the active presentation deck for an organization.

    Args:
        organization_id: Organization identifier

    Returns:
        Deck information with slides
    """
    ensure_user_org_access(current_user, organization_id)

    logger.info(
        "[PRESENTATIONS_API] Get active deck request: org=%s",
        organization_id
    )

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            # Get active deck with slides
            deck = await presentation_repo.get_active_deck_for_organization(
                organization_id=UUID(organization_id),
                include_slides=True
            )

            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"No active presentation deck found for organization {organization_id}"
                )

            logger.info(
                "[PRESENTATIONS_API] Found active deck: %s (%d slides)",
                deck.title,
                len(deck.slides)
            )

            # Convert to response format
            return {
                "deck": _serialize_deck(deck),
                "slides": [_serialize_slide(slide) for slide in deck.slides]
            }

    except HTTPException:
        raise

    except Exception as e:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to get deck: %s",
            str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to retrieve presentation deck: {str(e)}"
        )


@router.patch("/slides/{slide_id}")
async def update_slide(
    slide_id: str,
    update_data: UpdateSlideRequest,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Update presentation slide information.

    Args:
        slide_id: Slide UUID
        update_data: Fields to update (only provided fields will be updated)

    Returns:
        Updated slide information
    """
    logger.info(
        "[PRESENTATIONS_API] Update slide request: slide_id=%s",
        slide_id
    )

    try:
        # Convert slide_id to UUID
        try:
            slide_uuid = UUID(slide_id)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Invalid slide_id format"
            )

        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            slide_result = await db_session.execute(
                select(DBPresentationSlide).where(DBPresentationSlide.id == slide_uuid)
            )
            slide_row = slide_result.scalar_one_or_none()
            if not slide_row:
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide {slide_id} not found"
                )
            deck = await presentation_repo.get_by_id(slide_row.deck_id)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {slide_row.deck_id} not found"
                )
            ensure_user_org_access(current_user, str(deck.organization_id))

            was_prompt_facing = bool(deck.is_active and _resolve_slide_catalog_status(slide_row) == SLIDE_STATUS_ACTIVE)

            # Build update dict (only include provided fields)
            updates = {}
            if update_data.title is not None:
                updates["title"] = update_data.title
            if update_data.content_summary is not None:
                updates["content_summary"] = update_data.content_summary
            if update_data.key_points is not None:
                updates["key_points"] = update_data.key_points
            if update_data.visual_description is not None:
                updates["visual_description"] = update_data.visual_description
            if update_data.topics is not None:
                updates["topics"] = update_data.topics
            if update_data.use_case is not None:
                updates["use_case"] = update_data.use_case
            if "catalog_status" in update_data.model_fields_set:
                catalog_status = _normalize_slide_catalog_status(update_data.catalog_status)
                updates["catalog_status"] = catalog_status
                updates["is_active"] = catalog_status == SLIDE_STATUS_ACTIVE
            elif update_data.is_active is not None:
                catalog_status = SLIDE_STATUS_ACTIVE if update_data.is_active else SLIDE_STATUS_LIBRARY
                updates["catalog_status"] = catalog_status
                updates["is_active"] = update_data.is_active
            if "playlist_group" in update_data.model_fields_set:
                updates["playlist_group"] = normalize_playlist_group(update_data.playlist_group)

            if not updates:
                raise HTTPException(
                    status_code=400,
                    detail="No fields provided for update"
                )

            # Update slide
            slide = await presentation_repo.update_slide(slide_uuid, **updates)

            if not slide:
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide {slide_id} not found"
                )

            next_status = updates.get("catalog_status")
            if next_status == SLIDE_STATUS_ACTIVE and not deck.is_active:
                deck.is_active = True
                await db_session.flush()

            # Commit transaction
            await db_session.commit()
            is_prompt_facing = bool(deck.is_active and _resolve_slide_catalog_status(slide) == SLIDE_STATUS_ACTIVE)
            if (
                was_prompt_facing
                or is_prompt_facing
                or "catalog_status" in updates
                or "is_active" in updates
            ):
                await _sync_org_prompt_snapshot(deck.organization_id)

            logger.info(
                "[PRESENTATIONS_API] ✓ Updated slide %s: %s",
                slide_id,
                ", ".join(updates.keys())
            )

            return _serialize_slide(slide)

    except HTTPException:
        raise

    except Exception as e:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to update slide: %s",
            str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update slide: {str(e)}"
        )


@router.patch(
    "/organization/{organization_id}/slides/catalog/batch",
    response_model=BatchSlideCatalogUpdateResponse,
)
async def update_organization_slide_catalog_batch(
    organization_id: str,
    request: BatchSlideCatalogUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
) -> BatchSlideCatalogUpdateResponse:
    """Apply mixed slide active/group changes in one prompt snapshot sync."""
    if request.organization_id != organization_id:
        raise HTTPException(status_code=400, detail="organization_id mismatch")
    if not request.updates:
        raise HTTPException(status_code=400, detail="No slide updates provided")

    ensure_user_org_access(current_user, organization_id)
    try:
        org_uuid = UUID(organization_id)
        slide_uuids = [UUID(update.slide_id) for update in request.updates]
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid UUID format")

    updated = 0
    failed = 0
    catalog_changed = False
    results: List[Dict[str, Any]] = []

    try:
        async with get_postgres_session() as db_session:
            slide_result = await db_session.execute(
                select(DBPresentationSlide)
                .options(selectinload(DBPresentationSlide.deck))
                .where(DBPresentationSlide.id.in_(slide_uuids))
            )
            slides_by_id = {str(slide.id): slide for slide in slide_result.scalars().all()}

            for update in request.updates:
                slide = slides_by_id.get(update.slide_id)
                try:
                    if not slide:
                        raise ValueError("Slide not found")
                    if not slide.deck or slide.deck.organization_id != org_uuid:
                        raise ValueError("Slide does not belong to organization")

                    has_status_update = (
                        "catalog_status" in update.model_fields_set
                        or update.is_active is not None
                    )
                    if not has_status_update and "target_playlist_group" not in update.model_fields_set:
                        raise ValueError("No fields provided for update")

                    was_prompt_facing = _slide_is_prompt_facing(slide)
                    group_changed = False

                    if "catalog_status" in update.model_fields_set:
                        next_status = _normalize_slide_catalog_status(update.catalog_status)
                        _set_slide_catalog_status(slide, next_status)
                        if next_status == SLIDE_STATUS_ACTIVE and not slide.deck.is_active:
                            slide.deck.is_active = True
                    elif update.is_active is not None:
                        next_status = SLIDE_STATUS_ACTIVE if update.is_active else SLIDE_STATUS_LIBRARY
                        _set_slide_catalog_status(slide, next_status)
                        if update.is_active and not slide.deck.is_active:
                            slide.deck.is_active = True

                    if "target_playlist_group" in update.model_fields_set:
                        next_group = normalize_playlist_group(update.target_playlist_group)
                        current_group = normalize_playlist_group(slide.playlist_group)
                        group_changed = current_group != next_group
                        slide.playlist_group = next_group

                    is_prompt_facing = _slide_is_prompt_facing(slide)
                    if was_prompt_facing != is_prompt_facing:
                        catalog_changed = True
                    elif group_changed and (was_prompt_facing or is_prompt_facing):
                        catalog_changed = True

                    updated += 1
                    results.append({
                        "slide_id": update.slide_id,
                        "success": True,
                    })
                except Exception as item_exc:
                    failed += 1
                    results.append({
                        "slide_id": update.slide_id,
                        "success": False,
                        "error": str(item_exc),
                    })

            await db_session.commit()

        if catalog_changed:
            await _sync_org_prompt_snapshot(org_uuid)

        return BatchSlideCatalogUpdateResponse(
            updated=updated,
            failed=failed,
            catalog_changed=catalog_changed,
            results=results,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to batch update slides for org %s: %s",
            organization_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to batch update slides",
        )


async def _set_slide_active(
    slide_id: str,
    is_active: bool,
    current_user: UserResponse,
) -> Dict[str, Any]:
    """Set one slide's agent-facing lifecycle state."""
    try:
        slide_uuid = UUID(slide_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid slide_id format")

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            slide_result = await db_session.execute(
                select(DBPresentationSlide).where(DBPresentationSlide.id == slide_uuid)
            )
            slide_row = slide_result.scalar_one_or_none()
            if not slide_row:
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide {slide_id} not found",
                )

            deck = await presentation_repo.get_by_id(slide_row.deck_id)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {slide_row.deck_id} not found",
                )
            ensure_user_org_access(current_user, str(deck.organization_id))

            slide = await presentation_repo.set_slide_active(slide_uuid, is_active)
            if not slide:
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide {slide_id} not found",
                )

            # A slide cannot become prompt-facing while its source deck is
            # inactive, so adding one slide to the agent also re-enables the
            # parent deck. Removing a slide leaves sibling slides/deck state
            # untouched.
            if is_active and not deck.is_active:
                deck.is_active = True
                await db_session.flush()

            await db_session.commit()
            await _sync_org_prompt_snapshot(deck.organization_id)

            logger.info(
                "[PRESENTATIONS_API] ✓ %s slide %s (deck=%s)",
                "Activated" if is_active else "Deactivated",
                slide_id,
                deck.id,
            )

            return _serialize_slide(slide)

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to %s slide %s: %s",
            "activate" if is_active else "deactivate",
            slide_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to {'activate' if is_active else 'deactivate'} slide",
        )


@router.post("/slides/{slide_id}/activate")
async def activate_slide(
    slide_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Make a single presentation slide available to the agent."""
    return await _set_slide_active(slide_id, True, current_user)


@router.post("/slides/{slide_id}/deactivate")
async def deactivate_slide(
    slide_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Remove a single presentation slide from the agent without deleting it."""
    return await _set_slide_active(slide_id, False, current_user)


@router.delete("/slides/{slide_id}")
async def delete_slide(
    slide_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """Delete a single slide and its generated image while keeping the deck."""
    logger.info(
        "[PRESENTATIONS_API] Delete slide request: slide_id=%s",
        slide_id,
    )

    try:
        slide_uuid = UUID(slide_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid slide_id format")

    try:
        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            slide_result = await db_session.execute(
                select(DBPresentationSlide).where(DBPresentationSlide.id == slide_uuid)
            )
            slide = slide_result.scalar_one_or_none()
            if not slide:
                raise HTTPException(
                    status_code=404,
                    detail=f"Slide {slide_id} not found",
                )

            deck = await presentation_repo.get_by_id(slide.deck_id)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {slide.deck_id} not found",
                )
            ensure_user_org_access(current_user, str(deck.organization_id))
            if _resolve_slide_catalog_status(slide) != SLIDE_STATUS_IGNORED:
                raise HTTPException(
                    status_code=400,
                    detail="Only discarded slides can be deleted",
                )

            failed_image_deletion: Optional[Dict[str, Any]] = None
            if slide.image_url:
                storage_service = StorageService()
                try:
                    await storage_service.delete_file_by_url(slide.image_url)
                except Exception as exc:
                    logger.warning(
                        "[PRESENTATIONS_API] Failed to delete slide image %s: %s",
                        slide.image_url,
                        describe_exception(exc),
                    )
                    failed_image_deletion = {
                        "file_type": "slide_image",
                        "slide_number": slide.slide_number,
                        "image_url": slide.image_url,
                        "error": describe_exception(exc),
                    }

            deleted_slide_number = slide.slide_number
            deleted = await presentation_repo.delete_slide(slide_uuid)
            if not deleted:
                raise HTTPException(
                    status_code=500,
                    detail="Failed to delete slide from database",
                )

            deck.total_slides = await presentation_repo.count_slides_for_deck(deck.id)
            await db_session.flush()
            await db_session.commit()

            logger.info(
                "[PRESENTATIONS_API] ✓ Deleted slide %s from deck %s",
                slide_id,
                deck.id,
            )

            return {
                "message": "Slide deleted successfully",
                "slide_id": slide_id,
                "deck_id": str(deck.id),
                "deck_title": deck.title,
                "organization_id": str(deck.organization_id),
                "slide_number": deleted_slide_number,
                "remaining_slides": deck.total_slides,
                "image_deleted": failed_image_deletion is None,
                "failed_deletions": [failed_image_deletion] if failed_image_deletion else None,
            }

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to delete slide %s: %s",
            slide_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to delete slide",
        )


@router.post("/organization/{organization_id}/slides/delete", response_model=BulkDeleteSlidesResponse)
async def bulk_delete_slides(
    organization_id: str,
    request: BulkDeleteSlidesRequest,
    current_user: UserResponse = Depends(get_current_user),
) -> BulkDeleteSlidesResponse:
    """Delete multiple discarded slides and generated images in one request."""
    try:
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    ensure_user_org_access(current_user, organization_id)
    if not request.slide_ids:
        raise HTTPException(status_code=400, detail="No slide_ids provided")

    parsed_slide_ids: List[UUID] = []
    requested_ids: List[str] = []
    invalid_ids: set[str] = set()
    results: List[Dict[str, Any]] = []
    seen: set[str] = set()

    for slide_id in request.slide_ids:
        if slide_id in seen:
            continue
        seen.add(slide_id)
        requested_ids.append(slide_id)
        try:
            parsed_slide_ids.append(UUID(slide_id))
        except ValueError:
            invalid_ids.add(slide_id)
            results.append({
                "slide_id": slide_id,
                "success": False,
                "error": "Invalid slide_id format",
            })

    deleted = 0

    try:
        async with get_postgres_session() as db_session:
            if parsed_slide_ids:
                slide_result = await db_session.execute(
                    select(DBPresentationSlide)
                    .options(selectinload(DBPresentationSlide.deck))
                    .where(DBPresentationSlide.id.in_(parsed_slide_ids))
                )
                slides_by_id = {str(slide.id): slide for slide in slide_result.scalars().all()}
            else:
                slides_by_id = {}

            storage_service: Optional[StorageService] = None
            touched_deck_ids: set[UUID] = set()

            for slide_id in requested_ids:
                if slide_id in invalid_ids:
                    continue

                slide = slides_by_id.get(slide_id)
                if not slide:
                    results.append({
                        "slide_id": slide_id,
                        "success": False,
                        "error": "Slide not found",
                    })
                    continue

                if not slide.deck or slide.deck.organization_id != org_uuid:
                    results.append({
                        "slide_id": slide_id,
                        "success": False,
                        "error": "Slide does not belong to organization",
                    })
                    continue

                if _resolve_slide_catalog_status(slide) != SLIDE_STATUS_IGNORED:
                    results.append({
                        "slide_id": slide_id,
                        "success": False,
                        "error": "Only discarded slides can be deleted",
                    })
                    continue

                failed_image_deletion: Optional[Dict[str, Any]] = None
                if slide.image_url:
                    storage_service = storage_service or StorageService()
                    try:
                        await storage_service.delete_file_by_url(slide.image_url)
                    except Exception as exc:
                        logger.warning(
                            "[PRESENTATIONS_API] Failed to delete slide image %s: %s",
                            slide.image_url,
                            describe_exception(exc),
                        )
                        failed_image_deletion = {
                            "file_type": "slide_image",
                            "slide_number": slide.slide_number,
                            "image_url": slide.image_url,
                            "error": describe_exception(exc),
                        }

                deck_id = slide.deck_id
                deck_title = slide.deck.title if slide.deck else None
                slide_number = slide.slide_number
                await db_session.delete(slide)
                deleted += 1
                touched_deck_ids.add(deck_id)
                results.append({
                    "slide_id": slide_id,
                    "success": True,
                    "deck_id": str(deck_id),
                    "deck_title": deck_title,
                    "slide_number": slide_number,
                    "image_deleted": failed_image_deletion is None,
                    "failed_deletions": [failed_image_deletion] if failed_image_deletion else None,
                })

            await db_session.flush()
            presentation_repo = PresentationRepository(db_session)
            for deck_id in touched_deck_ids:
                deck = await presentation_repo.get_by_id(deck_id)
                if deck:
                    deck.total_slides = await presentation_repo.count_slides_for_deck(deck.id)

            await db_session.flush()
            await db_session.commit()

            failed = len([result for result in results if not result.get("success")])
            return BulkDeleteSlidesResponse(
                deleted=deleted,
                failed=failed,
                catalog_changed=False,
                results=results,
            )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to bulk delete slides for org %s: %s",
            organization_id,
            describe_exception(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail="Failed to bulk delete slides",
        )


@router.patch("/decks/{deck_id}")
async def update_deck(
    deck_id: str,
    update_data: UpdateDeckRequest,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Update presentation deck information.

    Args:
        deck_id: Deck UUID
        update_data: Fields to update (only provided fields will be updated)

    Returns:
        Updated deck information
    """
    logger.info(
        "[PRESENTATIONS_API] Update deck request: deck_id=%s",
        deck_id
    )

    try:
        # Convert deck_id to UUID
        try:
            deck_uuid = UUID(deck_id)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Invalid deck_id format"
            )

        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            # Get the deck first
            deck = await presentation_repo.get_by_id(deck_uuid)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found"
                )
            ensure_user_org_access(current_user, str(deck.organization_id))

            # Build update dict (only include provided fields)
            updates_made = []

            if update_data.title is not None:
                deck.title = update_data.title
                updates_made.append("title")

            if update_data.description is not None:
                deck.description = update_data.description
                updates_made.append("description")

            if update_data.is_active is not None:
                # Multiple decks may be active simultaneously; flipping this
                # deck's flag does not affect its siblings.
                deck.is_active = update_data.is_active
                updates_made.append("is_active")

            if not updates_made:
                raise HTTPException(
                    status_code=400,
                    detail="No fields provided for update"
                )

            # Commit transaction
            await db_session.flush()
            await db_session.refresh(deck)
            await db_session.commit()
            await _sync_org_prompt_snapshot(deck.organization_id)

            logger.info(
                "[PRESENTATIONS_API] ✓ Updated deck %s: %s",
                deck_id,
                ", ".join(updates_made)
            )

            # Return updated deck
            return _serialize_deck(deck)

    except HTTPException:
        raise

    except Exception as e:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to update deck: %s",
            str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update deck: {str(e)}"
        )


@router.delete("/decks/{deck_id}")
async def delete_deck(
    deck_id: str,
    current_user: UserResponse = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Delete a presentation deck and all associated data.

    This endpoint:
    1. Deletes all slide images from Supabase Storage
    2. Deletes the deck from the database (slides cascade automatically)
    3. Returns deletion confirmation

    Args:
        deck_id: Deck UUID

    Returns:
        Deletion confirmation with details
    """
    logger.info(
        "[PRESENTATIONS_API] Delete deck request: deck_id=%s",
        deck_id
    )

    try:
        # Convert deck_id to UUID
        try:
            deck_uuid = UUID(deck_id)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Invalid deck_id format"
            )

        async with get_postgres_session() as db_session:
            presentation_repo = PresentationRepository(db_session)

            # Get the deck with slides before deleting
            deck = await presentation_repo.get_by_id(deck_uuid)
            if not deck:
                raise HTTPException(
                    status_code=404,
                    detail=f"Deck {deck_id} not found"
                )
            ensure_user_org_access(current_user, str(deck.organization_id))

            # Load slides to get image URLs for storage deletion
            slides = await presentation_repo.get_slides_for_deck(deck_uuid)

            logger.info(
                "[PRESENTATIONS_API] Deleting deck %s (%d slides)",
                deck.title,
                len(slides)
            )

            # Delete from storage
            storage_service = StorageService()
            deleted_images = 0
            failed_deletions = []

            # 1. Delete original presentation file (PPTX/PDF)
            original_file_deleted = False
            if deck.storage_path:
                try:
                    await storage_service.delete_file(deck.storage_path)
                    original_file_deleted = True
                    logger.info(
                        "[PRESENTATIONS_API] Deleted original file: %s",
                        deck.storage_path
                    )
                except Exception as e:
                    logger.warning(
                        "[PRESENTATIONS_API] Failed to delete original file %s: %s",
                        deck.storage_path,
                        str(e)
                    )
                    failed_deletions.append({
                        "file_type": "original_presentation",
                        "path": deck.storage_path,
                        "error": str(e)
                    })

            # 2. Delete all slide images
            for slide in slides:
                try:
                    await storage_service.delete_file_by_url(slide.image_url)
                    deleted_images += 1
                except Exception as e:
                    logger.warning(
                        "[PRESENTATIONS_API] Failed to delete slide image %s: %s",
                        slide.image_url,
                        str(e)
                    )
                    failed_deletions.append({
                        "file_type": "slide_image",
                        "slide_number": slide.slide_number,
                        "image_url": slide.image_url,
                        "error": str(e)
                    })

            # Delete deck from database (slides cascade automatically)
            deleted = await presentation_repo.delete_deck(deck_uuid)

            if not deleted:
                raise HTTPException(
                    status_code=500,
                    detail="Failed to delete deck from database"
                )

            # Commit transaction
            await db_session.commit()
            await _sync_org_prompt_snapshot(deck.organization_id)

            logger.info(
                "[PRESENTATIONS_API] ✓ Deleted deck %s (original: %s, images: %d/%d)",
                deck_id,
                "✓" if original_file_deleted else "✗",
                deleted_images,
                len(slides)
            )

            return {
                "message": "Deck deleted successfully",
                "deck_id": str(deck.id),
                "deck_title": deck.title,
                "organization_id": str(deck.organization_id),
                "slides_deleted": len(slides),
                "images_deleted": deleted_images,
                "original_file_deleted": original_file_deleted,
                "failed_deletions": failed_deletions if failed_deletions else None
            }

    except HTTPException:
        raise

    except Exception as e:
        logger.error(
            "[PRESENTATIONS_API] ✗ Failed to delete deck: %s",
            str(e),
            exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete deck: {str(e)}"
        )
