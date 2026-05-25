"""Demo tenant readiness and local asset routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.session_dependency import get_session
from db.models.organization import Organization
from db.models.organization_knowledge_asset import OrganizationKnowledgeAsset
from db.models.organization_video import OrganizationVideo
from db.models.people_profile import PeopleProfile
from db.models.presentation import PresentationDeck, PresentationSlide
from db.models.prompt_version_metadata import PromptVersionMetadata
from db.models.sales_agent import SalesAgent
from db.models.session_recording import SessionRecording
from db.models.slack_integration import SlackIntegration
from db.models.video_segment import VideoSegment
from .config import DEMO_ASSET_ROOT, DEMO_ORGANIZATION_ID, demo_mode_enabled

router = APIRouter(prefix="/api/demo", tags=["Demo"])


@router.get("/assets/{asset_path:path}")
async def get_demo_asset(asset_path: str):
    """Serve bundled demo assets from the prepared snapshot."""
    resolved = (DEMO_ASSET_ROOT / asset_path).resolve()
    try:
        resolved.relative_to(DEMO_ASSET_ROOT)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")

    if not resolved.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found")

    return FileResponse(resolved)


async def _count(session: AsyncSession, model, *criteria) -> int:
    stmt = select(func.count()).select_from(model)
    for criterion in criteria:
        stmt = stmt.where(criterion)
    result = await session.execute(stmt)
    return int(result.scalar_one() or 0)


@router.get("/health")
async def demo_health(session: AsyncSession = Depends(get_session)):
    """Validate that the bundled demo tenant has enough data for widget demos."""
    org = await session.get(Organization, DEMO_ORGANIZATION_ID)
    checks = {
        "organization": org is not None,
        "knowledge_assets": await _count(
            session,
            OrganizationKnowledgeAsset,
            OrganizationKnowledgeAsset.organization_id == DEMO_ORGANIZATION_ID,
            OrganizationKnowledgeAsset.processing_status == "completed",
        ),
        "videos": await _count(
            session,
            OrganizationVideo,
            OrganizationVideo.organization_id == DEMO_ORGANIZATION_ID,
            OrganizationVideo.status == "ready",
        ),
        "video_segments": await _count(
            session,
            VideoSegment,
            VideoSegment.organization_video_id.in_(
                select(OrganizationVideo.id).where(
                    OrganizationVideo.organization_id == DEMO_ORGANIZATION_ID
                )
            ),
        ),
        "presentation_decks": await _count(
            session,
            PresentationDeck,
            PresentationDeck.organization_id == DEMO_ORGANIZATION_ID,
            PresentationDeck.is_active == True,
        ),
        "presentation_slides": await _count(
            session,
            PresentationSlide,
            PresentationSlide.deck_id.in_(
                select(PresentationDeck.id).where(
                    PresentationDeck.organization_id == DEMO_ORGANIZATION_ID,
                    PresentationDeck.is_active == True,
                )
            ),
        ),
        "sessions": await _count(
            session,
            SessionRecording,
            SessionRecording.organization_id == DEMO_ORGANIZATION_ID,
        ),
        "people": await _count(
            session,
            PeopleProfile,
            PeopleProfile.organization_id == DEMO_ORGANIZATION_ID,
        ),
        "sales_agents": await _count(
            session,
            SalesAgent,
            SalesAgent.organization_id == DEMO_ORGANIZATION_ID,
        ),
        "prompt_versions": await _count(
            session,
            PromptVersionMetadata,
            PromptVersionMetadata.organization_id == DEMO_ORGANIZATION_ID,
        ),
        "slack_integrations": await _count(
            session,
            SlackIntegration,
            SlackIntegration.organization_id == DEMO_ORGANIZATION_ID,
        ),
    }
    expected_asset_paths = [
        "security/soc2-security-packet.md",
        "security/data-retention-faq.md",
        "sales/pricing-packaging-one-pager.md",
        "product/crm-migration-checklist.md",
        "videos/hobbes-demo-workspace-tour.mp4",
        "decks/hobbes-sales-deck-01212026/slide-01.svg",
        "decks/hobbes-sales-deck-01212026/slide-02.svg",
        "decks/hobbes-sales-deck-01212026/slide-03.svg",
        "decks/hobbes-sales-deck-01212026/slide-04.svg",
        "decks/hobbes-sales-deck-01212026/slide-05.svg",
        "decks/hobbes-sales-deck-01212026/slide-06.svg",
        "thumbnails/hobbes-session-thumb.svg",
    ]
    asset_files = {
        path: (DEMO_ASSET_ROOT / path).is_file()
        for path in expected_asset_paths
    }
    ready = (
        checks["organization"]
        and checks["knowledge_assets"] >= 4
        and checks["videos"] >= 1
        and checks["video_segments"] >= 4
        and checks["presentation_decks"] >= 1
        and checks["presentation_slides"] >= 6
        and checks["sessions"] >= 3
        and checks["people"] >= 3
        and checks["sales_agents"] >= 1
        and checks["prompt_versions"] >= 2
        and checks["slack_integrations"] >= 1
        and all(asset_files.values())
    )
    return {
        "ready": ready,
        "demo_mode": demo_mode_enabled(),
        "organization_id": str(DEMO_ORGANIZATION_ID),
        "checks": checks,
        "asset_files": asset_files,
    }
