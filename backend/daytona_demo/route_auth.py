"""Authentication and organization-access helpers for Daytona demo routes."""

from __future__ import annotations

import os
from contextvars import ContextVar
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auth.dependencies import ensure_user_org_access
from auth.schemas import UserResponse
from auth.services import AuthService
from auth.session_dependency import get_session
from widget.daytona_launch import verify_widget_daytona_sandbox_access_token

from .service import LABEL_ORGANIZATION_ID, DaytonaSandboxSummary

optional_security = HTTPBearer(auto_error=False)
widget_sandbox_access_payload: ContextVar[dict[str, Any] | None] = ContextVar(
    "daytona_widget_sandbox_access_payload",
    default=None,
)


def auth_bypass_enabled() -> bool:
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
    raw_value = os.getenv("DAYTONA_DEMO_AUTH_BYPASS", "")
    return env != "prod" and raw_value.strip().lower() in {"1", "true", "yes", "on"}


async def get_daytona_demo_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(optional_security),
):
    widget_sandbox_access_payload.set(None)
    if auth_bypass_enabled():
        return None
    sandbox_id = str(request.path_params.get("sandbox_id") or "").strip()
    query_token = (
        request.query_params.get("sandbox_access_token")
        or request.query_params.get("daytona_access_token")
        or ""
    ).strip()
    bearer_token = credentials.credentials.strip() if credentials else ""
    for token in (bearer_token, query_token):
        if not token or not sandbox_id:
            continue
        payload = verify_widget_daytona_sandbox_access_token(token, sandbox_id=sandbox_id)
        if payload is not None:
            widget_sandbox_access_payload.set(payload)
            return None

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    async for session in get_session():
        auth_service = AuthService(session)
        session_info = await auth_service.validate_session_token(token)
        if not session_info:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

        user = await auth_service.get_current_user(token)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer"},
    )


def ensure_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    widget_payload = widget_sandbox_access_payload.get()
    if widget_payload is not None and widget_payload.get("organization_id") == organization_id:
        return
    if current_user is None and auth_bypass_enabled():
        return
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    ensure_user_org_access(current_user, organization_id)


def ensure_sandbox_org_access(
    *,
    sandbox: DaytonaSandboxSummary,
    organization_id: str,
    current_user: UserResponse | None,
) -> None:
    ensure_org_access(current_user, organization_id)
    widget_payload = widget_sandbox_access_payload.get()
    if widget_payload is not None and widget_payload.get("sandbox_id") != sandbox.sandbox_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox not found for this organization.",
        )
    sandbox_org_id = sandbox.labels.get(LABEL_ORGANIZATION_ID) or sandbox.organization_id
    if sandbox_org_id != organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sandbox not found for this organization.",
        )
