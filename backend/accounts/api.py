"""
Accounts API endpoints.

Provides org-scoped paginated list, dashboard metrics, account detail,
per-account user list, and CSV export. Uses Pydantic schemas for input
validation at the API boundary.
"""
from __future__ import annotations

import csv
import io
import logging
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from auth.dependencies import ensure_user_org_access, get_current_user
from auth.schemas import UserResponse
from common.uuid_utils import UUIDUtils
from db.postgres.postgres_session import get_postgres_session
from db.repositories.account_repository import AccountRepository
from db.repositories.organization_repository import OrganizationRepository

from .schemas import (
    AccountDetail,
    AccountDetailResponse,
    AccountUser,
    AccountUsersResponse,
    AccountSummary,
    AccountsListQuery,
    AccountsListResponse,
    AccountsMetricsResponse,
    HealthBand,
    SortBy,
    SortDirection,
    normalize_account_domain,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/accounts", tags=["Accounts"])


# ─── Helpers ──────────────────────────────────────────────────────────────────


async def _resolve_org(session, organization_id: str, current_user: UserResponse) -> str:
    """Resolve org by UUID or legacy ID and verify access."""
    org_repo = OrganizationRepository(session)
    if UUIDUtils.is_valid_uuid(organization_id):
        organization = await org_repo.get_by_id(organization_id)
    else:
        organization = await org_repo.get_by_legacy_firestore_id(organization_id)

    if not organization:
        raise HTTPException(status_code=404, detail=f"Organization not found: {organization_id}")

    org_id = str(organization.id)
    ensure_user_org_access(current_user, org_id)
    return org_id


def _filters_from_query(q: AccountsListQuery) -> Dict[str, Any]:
    """Build the filter dict consumed by AccountRepository.get_accounts_list."""
    filters: Dict[str, Any] = {}
    if q.search:
        filters["search"] = q.search
    if q.health:
        filters["health"] = q.health
    if q.min_users is not None:
        filters["min_users"] = q.min_users
    if q.date_from:
        filters["date_from"] = q.date_from
    if q.date_to:
        filters["date_to"] = q.date_to
    return filters


def _people_profile_to_account_user(p) -> AccountUser:
    """Map a PeopleProfile ORM row to the AccountUser response schema."""
    qual = p.updated_qualification_status or p.qualification_status
    return AccountUser(
        email=p.email,
        name=p.name,
        total_sessions=int(p.total_sessions or 0),
        buying_intent=p.buying_intent,
        qualification_status=qual,
        last_seen_at=p.last_seen_at.isoformat() if p.last_seen_at else None,
        summary_markdown=getattr(p, "summary_markdown", None),
    )


# ─── Endpoints ────────────────────────────────────────────────────────────────


@router.get(
    "/organizations/{organization_id}/metrics",
    response_model=AccountsMetricsResponse,
)
async def get_accounts_metrics(
    organization_id: str = Path(..., description="Organization ID"),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    current_user: UserResponse = Depends(get_current_user),
):
    try:
        if date_from and date_to and date_to < date_from:
            raise HTTPException(status_code=400, detail="date_to must be >= date_from")

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            repo = AccountRepository(session)
            metrics = await repo.get_metrics(org_id, date_from=date_from, date_to=date_to)
            return AccountsMetricsResponse(**metrics)
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Error getting accounts metrics for org %s", organization_id, exc_info=True
        )
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get(
    "/organizations/{organization_id}/list",
    response_model=AccountsListResponse,
)
async def get_accounts_list(
    organization_id: str = Path(..., description="Organization ID"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, max_length=200),
    health: Optional[str] = Query(None, description="Comma-separated health bands"),
    min_users: Optional[int] = Query(None, ge=1),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    sort_by: SortBy = Query(SortBy.LAST_SEEN_AT),
    sort_direction: SortDirection = Query(SortDirection.DESC),
    current_user: UserResponse = Depends(get_current_user),
):
    try:
        # Boundary validation via Pydantic model (covers cross-field rules
        # like date_to>=date_from and the health enum membership).
        try:
            q = AccountsListQuery(
                limit=limit,
                offset=offset,
                search=search,
                health=health,
                min_users=min_users,
                date_from=date_from,
                date_to=date_to,
                sort_by=sort_by,
                sort_direction=sort_direction,
            )
        except ValidationError as ve:
            raise HTTPException(status_code=400, detail=ve.errors())

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            repo = AccountRepository(session)

            filters = _filters_from_query(q)
            rows = await repo.get_accounts_list(
                org_id,
                filters=filters,
                sort_by=q.sort_by.value,
                sort_direction=q.sort_direction.value,
                limit=q.limit,
                offset=q.offset,
            )
            total = await repo.get_accounts_count(org_id, filters=filters)

            accounts = [
                AccountSummary(
                    account_domain=row["account_domain"],
                    company_name=row.get("company_name"),
                    total_users=row.get("total_users") or 0,
                    total_sessions=row.get("total_sessions") or 0,
                    booked_sessions=row.get("booked_sessions") or 0,
                    high_intent_users=row.get("high_intent_users") or 0,
                    qualified_users=row.get("qualified_users") or 0,
                    last_seen_at=row.get("last_seen_at"),
                    enrichment_status=row.get("enrichment_status") or "pending",
                    health_band=row.get("health_band") or "neutral",
                )
                for row in rows
            ]

            return AccountsListResponse(
                accounts=accounts,
                total=total,
                limit=q.limit,
                offset=q.offset,
            )
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Error getting accounts list for org %s", organization_id, exc_info=True
        )
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get(
    "/organizations/{organization_id}/account",
    response_model=AccountDetailResponse,
)
async def get_account_detail(
    organization_id: str = Path(..., description="Organization ID"),
    account_domain: str = Query(..., description="Registrable account domain"),
    users_limit: int = Query(50, ge=1, le=200),
    users_offset: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    try:
        try:
            normalized_domain = normalize_account_domain(account_domain)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            repo = AccountRepository(session)

            row = await repo.get_account_with_health(org_id, normalized_domain)
            if row is None:
                raise HTTPException(status_code=404, detail="Account not found")

            users, total_users = await repo.get_users_for_account(
                org_id,
                normalized_domain,
                limit=users_limit,
                offset=users_offset,
            )

            account_detail = AccountDetail(
                account_domain=row["account_domain"],
                company_name=row.get("company_name"),
                total_users=row.get("total_users") or 0,
                total_sessions=row.get("total_sessions") or 0,
                booked_sessions=row.get("booked_sessions") or 0,
                high_intent_users=row.get("high_intent_users") or 0,
                qualified_users=row.get("qualified_users") or 0,
                last_seen_at=row.get("last_seen_at"),
                enrichment_status=row.get("enrichment_status") or "pending",
                health_band=row.get("health_band") or "neutral",
                summary_markdown=row.get("summary_markdown"),
                total_time_spent_seconds=int(row.get("total_time_spent_seconds") or 0),
            )

            return AccountDetailResponse(
                account=account_detail,
                users=[_people_profile_to_account_user(u) for u in users],
                total_users=total_users,
            )
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Error getting account detail for org=%s domain=%s",
            organization_id,
            account_domain,
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get(
    "/organizations/{organization_id}/account/users",
    response_model=AccountUsersResponse,
)
async def get_account_users(
    organization_id: str = Path(..., description="Organization ID"),
    account_domain: str = Query(..., description="Registrable account domain"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    try:
        try:
            normalized_domain = normalize_account_domain(account_domain)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)
            repo = AccountRepository(session)

            users, total = await repo.get_users_for_account(
                org_id, normalized_domain, limit=limit, offset=offset
            )
            return AccountUsersResponse(
                users=[_people_profile_to_account_user(u) for u in users],
                total=total,
                limit=limit,
                offset=offset,
            )
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Error getting account users for org=%s domain=%s",
            organization_id,
            account_domain,
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail="Internal server error")


# ─── CSV export ───────────────────────────────────────────────────────────────


async def _stream_accounts_csv(
    org_id: str,
    filters: Dict[str, Any],
    sort_by: str,
    sort_direction: str,
    page_size: int = 500,
) -> AsyncGenerator[str, None]:
    """Stream the accounts CSV in pages to avoid loading everything in memory."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Account Domain",
            "Company Name",
            "Total Users",
            "Total Sessions",
            "Booked Sessions",
            "High-Intent Users",
            "Qualified Users",
            "Last Seen",
            "Health",
        ]
    )
    yield output.getvalue()
    output.seek(0)
    output.truncate(0)

    async with get_postgres_session() as session:
        repo = AccountRepository(session)
        offset = 0
        while True:
            rows = await repo.get_accounts_list(
                org_id,
                filters=filters,
                sort_by=sort_by,
                sort_direction=sort_direction,
                limit=page_size,
                offset=offset,
            )
            if not rows:
                break

            for row in rows:
                writer.writerow(
                    [
                        row.get("account_domain") or "",
                        row.get("company_name") or "",
                        row.get("total_users") or 0,
                        row.get("total_sessions") or 0,
                        row.get("booked_sessions") or 0,
                        row.get("high_intent_users") or 0,
                        row.get("qualified_users") or 0,
                        row.get("last_seen_at") or "",
                        row.get("health_band") or "",
                    ]
                )

            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

            offset += len(rows)
            if len(rows) < page_size:
                break


@router.get("/organizations/{organization_id}/export-csv")
async def export_accounts_csv(
    organization_id: str = Path(..., description="Organization ID"),
    search: Optional[str] = Query(None, max_length=200),
    health: Optional[str] = Query(None),
    min_users: Optional[int] = Query(None, ge=1),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    sort_by: SortBy = Query(SortBy.LAST_SEEN_AT),
    sort_direction: SortDirection = Query(SortDirection.DESC),
    current_user: UserResponse = Depends(get_current_user),
):
    try:
        try:
            q = AccountsListQuery(
                limit=200,
                offset=0,
                search=search,
                health=health,
                min_users=min_users,
                date_from=date_from,
                date_to=date_to,
                sort_by=sort_by,
                sort_direction=sort_direction,
            )
        except ValidationError as ve:
            raise HTTPException(status_code=400, detail=ve.errors())

        async with get_postgres_session() as session:
            org_id = await _resolve_org(session, organization_id, current_user)

        filters = _filters_from_query(q)
        return StreamingResponse(
            _stream_accounts_csv(
                org_id,
                filters=filters,
                sort_by=q.sort_by.value,
                sort_direction=q.sort_direction.value,
            ),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=accounts_export.csv"},
        )
    except HTTPException:
        raise
    except Exception:
        logger.error(
            "Error exporting accounts CSV for org %s", organization_id, exc_info=True
        )
        raise HTTPException(status_code=500, detail="Internal server error")
