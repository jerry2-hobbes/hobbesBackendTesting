"""Generic Daytona sandbox lifecycle routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from auth.schemas import UserResponse

from .response_builders import sandbox_to_response
from .route_auth import ensure_sandbox_org_access, get_daytona_demo_user
from .schemas import (
    DaytonaSandboxAccessRequest,
    DaytonaSandboxLogsResponse,
    DaytonaSandboxPreviewRequest,
    DaytonaSandboxPreviewResponse,
    DaytonaSandboxResponse,
)
from .service import DaytonaSandboxSummary, daytona_demo_service

router = APIRouter()


async def _describe_sandbox_or_502(sandbox_id: str) -> DaytonaSandboxSummary:
    try:
        return await daytona_demo_service.describe_sandbox(sandbox_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.get("/{sandbox_id}", response_model=DaytonaSandboxResponse)
async def get_daytona_demo_sandbox(
    sandbox_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    return sandbox_to_response(sandbox)


@router.post("/{sandbox_id}/preview", response_model=DaytonaSandboxResponse)
async def refresh_daytona_demo_preview(
    sandbox_id: str,
    request: DaytonaSandboxPreviewRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )

    try:
        preview = await daytona_demo_service.create_preview(
            sandbox_id,
            port=request.port,
            expires_in_seconds=request.expires_in_seconds,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    refreshed = await _describe_sandbox_or_502(sandbox_id)
    return sandbox_to_response(
        refreshed,
        preview=DaytonaSandboxPreviewResponse(
            url=preview.url,
            expires_in_seconds=preview.expires_in_seconds,
            port=preview.port,
        ),
    )


@router.get("/{sandbox_id}/logs", response_model=DaytonaSandboxLogsResponse)
async def get_daytona_demo_logs(
    sandbox_id: str,
    organization_id: str = Query(...),
    lines: int = Query(200, ge=1, le=1000),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        logs = await daytona_demo_service.tail_logs(sandbox_id, lines=lines)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return DaytonaSandboxLogsResponse(sandbox_id=sandbox_id, logs=logs)


@router.post("/{sandbox_id}/stop", response_model=DaytonaSandboxResponse)
async def stop_daytona_demo_sandbox(
    sandbox_id: str,
    request: DaytonaSandboxAccessRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=request.organization_id,
        current_user=current_user,
    )
    try:
        stopped = await daytona_demo_service.stop_sandbox(sandbox_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return sandbox_to_response(stopped)


@router.delete("/{sandbox_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_daytona_demo_sandbox(
    sandbox_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
):
    sandbox = await _describe_sandbox_or_502(sandbox_id)
    ensure_sandbox_org_access(
        sandbox=sandbox,
        organization_id=organization_id,
        current_user=current_user,
    )
    try:
        await daytona_demo_service.delete_sandbox(sandbox_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
