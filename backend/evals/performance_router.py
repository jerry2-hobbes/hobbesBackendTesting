from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import ensure_user_org_access, get_auth_service
from auth.schemas import UserResponse
from auth.session_dependency import get_session

from .performance_schemas import (
    PerformanceDataSource,
    PerformanceGranularity,
    PerformanceOverviewResponse,
    PerformanceRange,
    PerformanceSource,
    RubricChangesResponse,
    RubricDetailResponse,
    RubricHistoryResponse,
)
from .performance_service import PerformanceService

router = APIRouter(prefix="/api/evals/performance", tags=["Custom Eval Performance"])
_eval_bearer = HTTPBearer(auto_error=False)


async def _get_eval_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(_eval_bearer),
    auth_service=Depends(get_auth_service),
) -> UserResponse | None:
    if not credentials:
        return None
    token = credentials.credentials
    session_info = await auth_service.validate_session_token(token)
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await auth_service.get_current_user(token)


def _check_auth(current_user: UserResponse | None) -> None:
    if current_user is None and os.getenv("EVALS_ALLOW_UNAUTH", "false").lower() != "true":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")


def _check_org_access(current_user: UserResponse | None, organization_id: str) -> None:
    if current_user is None:
        return
    ensure_user_org_access(current_user, organization_id)


@router.get("/{org_id}/overview", response_model=PerformanceOverviewResponse)
async def get_performance_overview(
    org_id: str,
    range_name: PerformanceRange = Query(default="30d", alias="range"),
    granularity: PerformanceGranularity | None = Query(default=None),
    source: PerformanceSource = Query(default="custom"),
    data_source: PerformanceDataSource | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    set_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    service = PerformanceService(session)
    try:
        return await service.get_overview(
            organization_id=org_id,
            range_name=range_name,
            granularity=granularity,
            source=source,
            data_source=data_source,
            start=_parse_datetime(start),
            end=_parse_datetime(end),
            set_id=set_id,
            active_only=active_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{org_id}/rubrics/{criterion_key}", response_model=RubricDetailResponse)
async def get_rubric_detail(
    org_id: str,
    criterion_key: str,
    source: PerformanceSource = Query(default="custom"),
    data_source: PerformanceDataSource | None = Query(default=None),
    set_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    service = PerformanceService(session)
    try:
        return await service.get_rubric_detail(
            organization_id=org_id,
            criterion_key=criterion_key,
            source=source,
            data_source=data_source,
            set_id=set_id,
            active_only=active_only,
        )
    except ValueError as exc:
        if "not found" in str(exc).lower() or "do not support" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{org_id}/rubrics/{criterion_key}/history", response_model=RubricHistoryResponse)
async def get_rubric_history(
    org_id: str,
    criterion_key: str,
    range_name: PerformanceRange = Query(default="30d", alias="range"),
    granularity: PerformanceGranularity | None = Query(default=None),
    source: PerformanceSource = Query(default="custom"),
    data_source: PerformanceDataSource | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    set_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    service = PerformanceService(session)
    try:
        return await service.get_rubric_history(
            organization_id=org_id,
            criterion_key=criterion_key,
            range_name=range_name,
            granularity=granularity,
            source=source,
            data_source=data_source,
            start=_parse_datetime(start),
            end=_parse_datetime(end),
            set_id=set_id,
            active_only=active_only,
        )
    except ValueError as exc:
        if "not found" in str(exc).lower() or "do not support" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{org_id}/rubrics/{criterion_key}/changes", response_model=RubricChangesResponse)
async def get_rubric_changes(
    org_id: str,
    criterion_key: str,
    source: PerformanceSource = Query(default="custom"),
    data_source: PerformanceDataSource | None = Query(default=None),
    set_id: str | None = Query(default=None),
    active_only: bool = Query(default=True),
    current_user: UserResponse | None = Depends(_get_eval_user_optional),
    session: AsyncSession = Depends(get_session),
):
    _check_auth(current_user)
    _check_org_access(current_user, org_id)

    service = PerformanceService(session)
    try:
        return await service.get_rubric_changes(
            organization_id=org_id,
            criterion_key=criterion_key,
            source=source,
            data_source=data_source,
            set_id=set_id,
            active_only=active_only,
        )
    except ValueError as exc:
        if "not found" in str(exc).lower() or "do not support" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))


def _parse_datetime(value: str | None):
    if not value:
        return None
    try:
        from datetime import datetime

        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed
    except ValueError as exc:
        raise ValueError(f"Invalid datetime '{value}'") from exc
