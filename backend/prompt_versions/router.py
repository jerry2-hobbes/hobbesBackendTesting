"""
Prompt Versions API router.

Provides endpoints for listing, viewing, and transitioning prompt versions
stored in Langfuse.
"""

import asyncio
import os
import logging
import secrets
import string
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from typing import Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.models.user import User
from db.models.prompt_version_metadata import PromptVersionMetadata
from db.repositories.sales_agent_repository import SalesAgentRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.prompt_version_metadata_repository import (
    PromptVersionMetadataRepository,
)
from demo.config import demo_mode_enabled
from prompt_optimizer.services.prompt_service import PromptService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/prompt-versions", tags=["Prompt Versions"])


# ── Schemas ──────────────────────────────────────────────────────────────

class PromptVersionItem(BaseModel):
    version: int
    status: str = Field(description="live, staging, or draft")
    labels: list[str]
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    created_by_user_id: Optional[str] = None
    created_by: Optional[str] = None
    created_by_avatar_url: Optional[str] = None
    summary: Optional[str] = None
    full_summary: Optional[str] = None


class VersionsListResponse(BaseModel):
    prompt_name: Optional[str] = None
    versions: list[PromptVersionItem]


class TransitionRequest(BaseModel):
    version: int
    action: str = Field(
        description="deploy_to_staging or publish_to_live"
    )


class TransitionResponse(BaseModel):
    success: bool
    version: int
    new_status: str
    message: str


class DeleteVersionResponse(BaseModel):
    success: bool
    version: int
    message: str


# ── Diff schema ──────────────────────────────────────────────────────────

class VersionDiffResponse(BaseModel):
    base_version: int
    compare_version: int
    base_status: str
    compare_status: str
    base_text: str = ""
    compare_text: str = ""
    is_latest: bool = False
    is_first_version: bool = False


# ── Helpers ──────────────────────────────────────────────────────────────

def _get_langfuse_client():
    """Get a Langfuse client instance for API operations."""
    from langfuse import Langfuse

    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY", "")
    base_url = os.environ.get("LANGFUSE_HOST", "https://us.cloud.langfuse.com")

    if not public_key or not secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Langfuse is not configured",
        )

    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        host=base_url,
    )


def _status_from_labels(labels: list[str]) -> str:
    """Derive version status from Langfuse labels."""
    if "production" in labels:
        return "live"
    if "staging" in labels:
        return "staging"
    return "draft"


async def _verify_access(
    org_id: UUID,
    user_id: UUID,
    session: AsyncSession,
) -> None:
    """Raise 403 if the user does not belong to the organization."""
    repo = OrganizationMemberRepository(session)
    is_member = await repo.is_user_organization_member(
        user_id=str(user_id),
        organization_id=str(org_id),
    )
    if not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User does not have access to this organization",
        )


async def _load_version_metadata_map(
    *,
    session: AsyncSession,
    org_id: UUID,
    prompt_name: str,
    version_numbers: list[int],
) -> dict[int, object]:
    try:
        repo = PromptVersionMetadataRepository(session)
        rows = await repo.get_by_prompt_versions(
            organization_id=org_id,
            prompt_name=prompt_name,
            versions=version_numbers,
        )
        return {row.version: row for row in rows}
    except Exception as exc:
        logger.warning(
            "Failed to load prompt version metadata for prompt '%s': %s",
            prompt_name,
            exc,
        )
        return {}


async def _load_user_map(
    *,
    session: AsyncSession,
    user_ids: list[UUID],
) -> dict[UUID, User]:
    if not user_ids:
        return {}

    try:
        result = await session.execute(select(User).where(User.id.in_(user_ids)))
        users = result.scalars().all()
        return {user.id: user for user in users if user.id}
    except Exception as exc:
        logger.warning("Failed to load prompt version creators: %s", exc)
        return {}


def _generate_staging_slug() -> str:
    """Generate a random 8-char lowercase alphanumeric slug."""
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(8))


def _build_live_labels(org_uuid: UUID) -> list[str]:
    """Build the canonical custom labels for a live org prompt version."""
    short_org = org_uuid.hex[:12].lower()
    return [
        "production",
        "voice-agent",
        "org-specific",
        f"org-{short_org}",
    ]


# Labels auto-managed by Langfuse that must never be sent in update_prompt.
_AUTO_LABELS = {"latest"}


def _strip_auto_labels(labels: list[str]) -> list[str]:
    """Remove Langfuse auto-managed labels before updating."""
    return [l for l in labels if l not in _AUTO_LABELS]


def _labels_from_demo_source_type(source_type: Optional[str], org_uuid: UUID) -> list[str]:
    if source_type in {"demo_live", "demo_production", "live", "production"}:
        return _build_live_labels(org_uuid)
    if source_type in {"demo_staging", "staging"}:
        return ["staging", "voice-agent", "org-specific", f"org-{org_uuid.hex[:12].lower()}"]
    return ["draft", "voice-agent", "org-specific", f"org-{org_uuid.hex[:12].lower()}"]


async def _list_demo_metadata_versions(
    *,
    session: AsyncSession,
    org_uuid: UUID,
) -> Optional[VersionsListResponse]:
    if not demo_mode_enabled():
        return None

    result = await session.execute(
        select(PromptVersionMetadata)
        .where(PromptVersionMetadata.organization_id == org_uuid)
        .order_by(PromptVersionMetadata.version.desc())
    )
    rows = list(result.scalars().all())
    if not rows:
        return None

    creator_map = await _load_user_map(
        session=session,
        user_ids=[
            row.created_by_user_id
            for row in rows
            if getattr(row, "created_by_user_id", None) is not None
        ],
    )
    versions = []
    for row in rows:
        labels = _labels_from_demo_source_type(row.source_type, org_uuid)
        creator = creator_map.get(row.created_by_user_id) if row.created_by_user_id else None
        versions.append(
            PromptVersionItem(
                version=row.version,
                status=_status_from_labels(labels),
                labels=labels,
                created_at=row.created_at.isoformat() if row.created_at else None,
                updated_at=row.updated_at.isoformat() if row.updated_at else None,
                created_by_user_id=str(row.created_by_user_id) if row.created_by_user_id else None,
                created_by=row.created_by,
                created_by_avatar_url=getattr(creator, "photo_url", None),
                summary=row.summary,
                full_summary=row.full_summary,
            )
        )
    return VersionsListResponse(prompt_name=rows[0].prompt_name, versions=versions)


# ── Endpoints ────────────────────────────────────────────────────────────

@router.get("/{org_id}/versions", response_model=VersionsListResponse)
async def list_versions(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List all prompt versions for an organization."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )

    await _verify_access(org_uuid, current_user.id, session)

    prompt_service = PromptService()
    prompt_name = prompt_service.find_org_prompt_name(org_id)

    if not prompt_name:
        demo_response = await _list_demo_metadata_versions(
            session=session,
            org_uuid=org_uuid,
        )
        if demo_response is not None:
            return demo_response
        return VersionsListResponse(prompt_name=None, versions=[])

    try:
        client = _get_langfuse_client()
        response = client.api.prompts.list(name=prompt_name, limit=1)

        if not response.data:
            return VersionsListResponse(prompt_name=prompt_name, versions=[])

        prompt_meta = response.data[0]
        version_numbers: list[int] = getattr(prompt_meta, "versions", []) or []
        metadata_map = await _load_version_metadata_map(
            session=session,
            org_id=org_uuid,
            prompt_name=prompt_name,
            version_numbers=version_numbers,
        )
        metadata_user_ids = [
            row.created_by_user_id
            for row in metadata_map.values()
            if getattr(row, "created_by_user_id", None) is not None
        ]
        creator_map = await _load_user_map(
            session=session,
            user_ids=metadata_user_ids,
        )

        versions: list[PromptVersionItem] = []
        for v_num in version_numbers:
            try:
                v_detail = client.api.prompts.get(
                    prompt_name=prompt_name, version=v_num
                )
                labels = list(getattr(v_detail, "labels", []) or [])
                version_metadata = metadata_map.get(v_num)
                creator_user_id = getattr(version_metadata, "created_by_user_id", None)
                creator = creator_map.get(creator_user_id) if creator_user_id else None
                versions.append(
                    PromptVersionItem(
                        version=v_num,
                        status=_status_from_labels(labels),
                        labels=labels,
                        created_at=getattr(v_detail, "createdAt", None),
                        updated_at=getattr(v_detail, "updatedAt", None),
                        created_by_user_id=(
                            str(creator_user_id) if creator_user_id else None
                        ),
                        created_by=(
                            getattr(version_metadata, "created_by", None)
                            or getattr(v_detail, "createdBy", None)
                        ),
                        created_by_avatar_url=getattr(creator, "photo_url", None),
                        summary=getattr(version_metadata, "summary", None),
                        full_summary=getattr(version_metadata, "full_summary", None),
                    )
                )
            except Exception:
                logger.warning(
                    "Failed to fetch version %d for prompt '%s'",
                    v_num,
                    prompt_name,
                )
                continue

        versions.sort(key=lambda v: v.version, reverse=True)
        return VersionsListResponse(prompt_name=prompt_name, versions=versions)

    except HTTPException:
        raise
    except Exception as e:
        demo_response = await _list_demo_metadata_versions(
            session=session,
            org_uuid=org_uuid,
        )
        if demo_response is not None:
            return demo_response
        logger.error("Failed to list prompt versions: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list prompt versions",
        )


@router.get(
    "/{org_id}/versions/{version}/diff",
    response_model=VersionDiffResponse,
)
async def get_version_diff(
    org_id: str,
    version: int,
    compare_to: Optional[int] = Query(None, description="Version to compare against. When omitted, compares to N+1."),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Get diff between two prompt versions. Defaults to N vs N+1 when compare_to is omitted."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )

    await _verify_access(org_uuid, current_user.id, session)

    prompt_service = PromptService()
    prompt_name = prompt_service.find_org_prompt_name(org_id)

    if not prompt_name:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No prompt found for this organization",
        )

    try:
        client = _get_langfuse_client()

        # Fetch version metadata to find the full list of versions.
        meta_response = client.api.prompts.list(name=prompt_name, limit=1)
        if not meta_response.data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Prompt not found in Langfuse",
            )

        prompt_meta = meta_response.data[0]
        all_version_nums: list[int] = sorted(
            getattr(prompt_meta, "versions", []) or []
        )

        if version not in all_version_nums:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Version {version} not found",
            )

        if compare_to is not None:
            # ── Explicit comparison between two arbitrary versions ──
            if compare_to not in all_version_nums:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Version {compare_to} not found",
                )

            # Normalize: lower version is always base (left), higher is compare (right).
            base_v = min(version, compare_to)
            comp_v = max(version, compare_to)

            base_detail, compare_detail = await asyncio.gather(
                asyncio.to_thread(
                    client.api.prompts.get,
                    prompt_name=prompt_name,
                    version=base_v,
                ),
                asyncio.to_thread(
                    client.api.prompts.get,
                    prompt_name=prompt_name,
                    version=comp_v,
                ),
            )

            base_text = getattr(base_detail, "prompt", "") or ""
            compare_text = getattr(compare_detail, "prompt", "") or ""
            base_labels = list(getattr(base_detail, "labels", []) or [])
            compare_labels = list(getattr(compare_detail, "labels", []) or [])

            return VersionDiffResponse(
                base_version=base_v,
                compare_version=comp_v,
                base_status=_status_from_labels(base_labels),
                compare_status=_status_from_labels(compare_labels),
                base_text=base_text,
                compare_text=compare_text,
                is_latest=False,
                is_first_version=False,
            )

        # ── Default: compare version N with N+1 ──
        version_idx = all_version_nums.index(version)

        # Check if this is the latest (highest) version — no N+1 exists.
        if version_idx == len(all_version_nums) - 1:
            # Still need the selected version's status.
            selected = client.api.prompts.get(
                prompt_name=prompt_name, version=version
            )
            selected_labels = list(getattr(selected, "labels", []) or [])
            return VersionDiffResponse(
                base_version=version,
                compare_version=version,
                base_status=_status_from_labels(selected_labels),
                compare_status=_status_from_labels(selected_labels),
                is_latest=True,
            )

        next_version = all_version_nums[version_idx + 1]

        # Fetch both versions in parallel using asyncio.to_thread since
        # the Langfuse SDK client methods are synchronous.
        base_detail, compare_detail = await asyncio.gather(
            asyncio.to_thread(
                client.api.prompts.get,
                prompt_name=prompt_name,
                version=version,
            ),
            asyncio.to_thread(
                client.api.prompts.get,
                prompt_name=prompt_name,
                version=next_version,
            ),
        )

        base_text = getattr(base_detail, "prompt", "") or ""
        compare_text = getattr(compare_detail, "prompt", "") or ""
        base_labels = list(getattr(base_detail, "labels", []) or [])
        compare_labels = list(getattr(compare_detail, "labels", []) or [])

        return VersionDiffResponse(
            base_version=version,
            compare_version=next_version,
            base_status=_status_from_labels(base_labels),
            compare_status=_status_from_labels(compare_labels),
            base_text=base_text,
            compare_text=compare_text,
            is_latest=False,
            is_first_version=version_idx == 0 and len(all_version_nums) > 1,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Failed to compute diff for version %d of prompt '%s': %s",
            version,
            prompt_name,
            e,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to compute version diff",
        )


@router.post(
    "/{org_id}/versions/transition",
    response_model=TransitionResponse,
)
async def transition_version(
    org_id: str,
    body: TransitionRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Transition a prompt version between draft, staging, and live."""
    valid_actions = {"deploy_to_staging", "publish_to_live"}
    if body.action not in valid_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid action. Must be one of: {', '.join(sorted(valid_actions))}",
        )

    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )

    await _verify_access(org_uuid, current_user.id, session)

    prompt_service = PromptService()
    prompt_name = prompt_service.find_org_prompt_name(org_id)

    if not prompt_name:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No prompt found for this organization",
        )

    try:
        client = _get_langfuse_client()

        # Fetch all version metadata to find current staging/live versions
        meta_response = client.api.prompts.list(name=prompt_name, limit=1)
        if not meta_response.data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Prompt not found in Langfuse",
            )

        prompt_meta = meta_response.data[0]
        all_version_nums: list[int] = getattr(prompt_meta, "versions", []) or []

        # Build a map of version -> labels
        version_labels: dict[int, list[str]] = {}
        for v_num in all_version_nums:
            try:
                v_detail = client.api.prompts.get(
                    prompt_name=prompt_name, version=v_num
                )
                version_labels[v_num] = list(
                    getattr(v_detail, "labels", []) or []
                )
            except Exception:
                continue

        if body.version not in version_labels:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Version {body.version} not found",
            )

        target_labels = version_labels[body.version]
        target_is_staging = "staging" in target_labels

        current_live_version = next(
            (
                v_num for v_num, labels in version_labels.items()
                if v_num != body.version and "production" in labels
            ),
            None,
        )

        if body.action == "deploy_to_staging":
            # Add "staging" to target version (multiple versions can be staging)
            if "staging" not in target_labels:
                target_labels.append("staging")
            client.update_prompt(
                name=prompt_name,
                version=body.version,
                new_labels=_strip_auto_labels(target_labels),
            )

            # Ensure org has a staging_slug
            repo = SalesAgentRepository(session)
            agent = await repo.get_by_organization_id(org_uuid)
            if agent and not agent.staging_slug:
                agent.staging_slug = _generate_staging_slug()
                await session.flush()

            new_status = "staging"
            message = f"Version {body.version} deployed to staging"

        elif body.action == "publish_to_live":
            live_labels = _build_live_labels(org_uuid)
            client.update_prompt(
                name=prompt_name,
                version=body.version,
                new_labels=live_labels,
            )

            if target_is_staging and current_live_version is not None:
                client.update_prompt(
                    name=prompt_name,
                    version=current_live_version,
                    new_labels=["staging"],
                )

            try:
                from services.langfuse_service import _get_langfuse

                shared_langfuse = _get_langfuse()
                clear_prompt_cache = (
                    getattr(shared_langfuse, "clear_prompt_cache", None)
                    if shared_langfuse
                    else None
                )
                if callable(clear_prompt_cache):
                    clear_prompt_cache()
            except Exception:
                pass

            new_status = "live"
            message = f"Version {body.version} published to live"

        await session.commit()

        return TransitionResponse(
            success=True,
            version=body.version,
            new_status=new_status,
            message=message,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to transition version: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to transition version",
        )


@router.delete(
    "/{org_id}/versions/{version}",
    response_model=DeleteVersionResponse,
)
async def delete_version(
    org_id: str,
    version: int,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Delete a draft prompt version. Live and staging versions cannot be deleted."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )

    await _verify_access(org_uuid, current_user.id, session)

    prompt_service = PromptService()
    prompt_name = prompt_service.find_org_prompt_name(org_id)

    if not prompt_name:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No prompt found for this organization",
        )

    try:
        client = _get_langfuse_client()

        # Fetch version detail to check status.
        try:
            v_detail = await asyncio.to_thread(
                client.api.prompts.get,
                prompt_name=prompt_name,
                version=version,
            )
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Version {version} not found",
            )

        labels = list(getattr(v_detail, "labels", []) or [])
        version_status = _status_from_labels(labels)

        if version_status in ("live", "staging"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot delete a version that is {version_status}. Remove its label first.",
            )

        await asyncio.to_thread(
            client.api.prompts.delete, prompt_name, version=version
        )

        return DeleteVersionResponse(
            success=True,
            version=version,
            message=f"Version {version} deleted",
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to delete version %d: %s", version, e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete version",
        )
