"""
Pydantic schemas for Accounts API endpoints.

Enforces input validation at the API boundary:
  - limit <= 200, offset >= 0
  - min_users >= 1
  - date_to >= date_from
  - health_band enum (hot|warm|neutral)
  - sort_by / sort_direction enums
  - account_domain regex (RFC-1035 inspired; lowercase only)
"""
from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


# Strict registrable-domain shape. Lowercase letters/digits/hyphens, dot-
# separated, each label cannot start/end with a hyphen, two or more labels.
ACCOUNT_DOMAIN_REGEX = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
)


class HealthBand(str, Enum):
    HOT = "hot"
    WARM = "warm"
    NEUTRAL = "neutral"


class EnrichmentStatus(str, Enum):
    PENDING = "pending"
    ENRICHED = "enriched"
    FAILED = "failed"


class SortBy(str, Enum):
    LAST_SEEN_AT = "last_seen_at"
    TOTAL_USERS = "total_users"
    TOTAL_SESSIONS = "total_sessions"
    HIGH_INTENT_USERS = "high_intent_users"
    HEALTH_BAND = "health_band"


class SortDirection(str, Enum):
    ASC = "asc"
    DESC = "desc"


# ─── Response models ──────────────────────────────────────────────────────────

class AccountSummary(BaseModel):
    """One row in the accounts list."""
    account_domain: str
    company_name: Optional[str] = None
    total_users: int = 0
    total_sessions: int = 0
    booked_sessions: int = 0
    high_intent_users: int = 0
    qualified_users: int = 0
    last_seen_at: Optional[str] = None
    enrichment_status: str = "pending"
    health_band: str = "neutral"


class AccountDetail(AccountSummary):
    """Account row plus full detail fields."""
    summary_markdown: Optional[str] = None
    total_time_spent_seconds: int = 0


class AccountsListResponse(BaseModel):
    accounts: List[AccountSummary]
    total: int
    limit: int
    offset: int


class AccountsMetricsResponse(BaseModel):
    total_accounts: int = 0
    avg_users_per_account: float = 0.0
    total_high_intent_users: int = 0
    total_qualified_users: int = 0
    total_accounts_change: Optional[float] = None
    avg_users_per_account_change: Optional[float] = None
    total_high_intent_users_change: Optional[float] = None
    total_qualified_users_change: Optional[float] = None


class AccountUser(BaseModel):
    """Per-user row inside an account detail view."""
    email: str
    name: Optional[str] = None
    total_sessions: int = 0
    buying_intent: Optional[str] = None
    qualification_status: Optional[str] = None
    last_seen_at: Optional[str] = None
    summary_markdown: Optional[str] = None


class AccountUsersResponse(BaseModel):
    users: List[AccountUser]
    total: int
    limit: int
    offset: int


class AccountDetailResponse(BaseModel):
    account: AccountDetail
    users: List[AccountUser]
    total_users: int


# ─── Query-param validation containers ────────────────────────────────────────

class AccountsListQuery(BaseModel):
    """Validation container for the list endpoint's filters/sort/pagination."""
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)
    search: Optional[str] = Field(None, max_length=200)
    health: Optional[str] = None  # comma-separated list of HealthBand values
    min_users: Optional[int] = Field(None, ge=1)
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    sort_by: SortBy = SortBy.LAST_SEEN_AT
    sort_direction: SortDirection = SortDirection.DESC

    @field_validator("health")
    @classmethod
    def _validate_health(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        allowed = {h.value for h in HealthBand}
        parts = [p.strip() for p in value.split(",") if p.strip()]
        bad = [p for p in parts if p not in allowed]
        if bad:
            raise ValueError(f"Invalid health values: {bad}. Allowed: {sorted(allowed)}")
        return ",".join(parts)

    @model_validator(mode="after")
    def _validate_date_range(self) -> "AccountsListQuery":
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("date_to must be >= date_from")
        return self


class AccountDomainQuery(BaseModel):
    """Validation for the `account_domain` query parameter."""
    account_domain: str = Field(..., min_length=3, max_length=253)

    @field_validator("account_domain")
    @classmethod
    def _validate_domain(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if not ACCOUNT_DOMAIN_REGEX.match(normalized):
            raise ValueError("Invalid account_domain format")
        return normalized


def normalize_account_domain(raw: str) -> str:
    """Validate and normalize an account_domain string. Raises ValueError on failure."""
    normalized = (raw or "").strip().lower()
    if not ACCOUNT_DOMAIN_REGEX.match(normalized):
        raise ValueError("Invalid account_domain format")
    return normalized
