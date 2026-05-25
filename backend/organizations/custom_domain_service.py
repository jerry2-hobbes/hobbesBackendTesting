"""
Organization-scoped custom-domain management service.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth.repositories import UserRepository
from db.models.custom_domain import CustomDomain
from db.repositories.custom_domain_repository import CustomDomainRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.organization_repository import OrganizationRepository
from services.cloudflare_custom_hostname_service import (
    CloudflareCustomHostnameError,
    CloudflareCustomHostnameService,
    load_cloudflare_custom_hostname_config,
)

STATUS_REFRESH_TTL = timedelta(seconds=30)
DOMAIN_CACHE_TTL_SECONDS = 300


@dataclass
class DomainCacheEntry:
    organization_id: str
    expires_at: float


_DOMAIN_CACHE: dict[str, DomainCacheEntry] = {}


class CustomDomainService:
    """Business logic for organization custom domains and public resolution."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.custom_domain_repository = CustomDomainRepository(session)
        self.organization_repository = OrganizationRepository(session)
        self.organization_members_repository = OrganizationMemberRepository(session)
        self.user_repository = UserRepository(session)

    @staticmethod
    def normalize_domain(raw_domain: str) -> str:
        candidate = (raw_domain or "").strip().lower().rstrip(".")
        if not candidate:
            raise ValueError("A hostname is required")
        if "://" in candidate or "/" in candidate or "?" in candidate or "#" in candidate:
            raise ValueError("Enter a hostname only, without protocol or path")
        if ":" in candidate:
            raise ValueError("Ports are not supported in custom domains")
        if any(ch.isspace() for ch in candidate):
            raise ValueError("Hostnames cannot contain spaces")

        try:
            ascii_domain = candidate.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("Invalid hostname") from exc

        if len(ascii_domain) > 253:
            raise ValueError("Hostname is too long")

        labels = ascii_domain.split(".")
        if len(labels) < 2:
            raise ValueError("Enter a fully-qualified hostname like demo.acme.com")

        for label in labels:
            if not label or len(label) > 63:
                raise ValueError("Invalid hostname")
            if label.startswith("-") or label.endswith("-"):
                raise ValueError("Invalid hostname")
            if not re.fullmatch(r"[a-z0-9-]+", label):
                raise ValueError("Invalid hostname")

        return ascii_domain

    async def get_custom_domain(
        self,
        organization_id: UUID,
        user_id: UUID,
        *,
        force_refresh: bool = False,
    ) -> dict:
        await self._require_org_access(organization_id, user_id)
        config = load_cloudflare_custom_hostname_config()
        custom_domain = await self.custom_domain_repository.get_by_organization_id(organization_id)

        if custom_domain and custom_domain.cloudflare_hostname_id and self._should_refresh(custom_domain, force_refresh):
            await self._refresh_from_cloudflare(custom_domain)

        return {
            "custom_domain": self._serialize(custom_domain),
            "dns_target": config.fallback_origin,
        }

    async def create_custom_domain(
        self,
        organization_id: UUID,
        user_id: UUID,
        domain: str,
    ) -> dict:
        await self._require_org_admin(organization_id, user_id)
        config = load_cloudflare_custom_hostname_config()
        normalized_domain = self.normalize_domain(domain)

        existing_for_org = await self.custom_domain_repository.get_by_organization_id(organization_id)
        if existing_for_org:
            if existing_for_org.domain == normalized_domain:
                if existing_for_org.cloudflare_hostname_id and self._should_refresh(existing_for_org, True):
                    await self._refresh_from_cloudflare(existing_for_org)
                return {
                    "custom_domain": self._serialize(existing_for_org),
                    "dns_target": config.fallback_origin,
                }
            raise ValueError("This organization already has a custom domain. Delete it before adding a new one.")

        existing_for_domain = await self.custom_domain_repository.get_by_domain(normalized_domain)
        if existing_for_domain and existing_for_domain.organization_id != organization_id:
            raise ValueError("That hostname is already registered to another organization.")

        cloudflare = CloudflareCustomHostnameService(config)
        result = await cloudflare.create_custom_hostname(normalized_domain)
        status, raw_status, failure_reason = self._extract_status_details(result)

        try:
            custom_domain = await self.custom_domain_repository.create_custom_domain(
                organization_id=organization_id,
                domain=normalized_domain,
                cloudflare_hostname_id=result.get("id"),
                status=status,
                cloudflare_status=raw_status,
                failure_reason=failure_reason,
                last_checked_at=datetime.now(timezone.utc),
            )
            await self.session.commit()
            await self.session.refresh(custom_domain)
        except IntegrityError as exc:
            await self.session.rollback()
            raise ValueError("Failed to save the custom domain due to a uniqueness conflict.") from exc

        self._invalidate_domain_cache(normalized_domain)
        return {
            "custom_domain": self._serialize(custom_domain),
            "dns_target": config.fallback_origin,
        }

    async def delete_custom_domain(
        self,
        organization_id: UUID,
        user_id: UUID,
    ) -> dict:
        await self._require_org_admin(organization_id, user_id)
        custom_domain = await self.custom_domain_repository.get_by_organization_id(organization_id)
        if not custom_domain:
            return {"success": True}

        if custom_domain.cloudflare_hostname_id:
            cloudflare = CloudflareCustomHostnameService()
            await cloudflare.delete_custom_hostname(custom_domain.cloudflare_hostname_id)

        domain = custom_domain.domain
        await self.custom_domain_repository.delete_by_organization_id(organization_id)
        await self.session.commit()
        self._invalidate_domain_cache(domain)
        return {"success": True}

    async def resolve_organization_by_domain(self, domain: str) -> Optional[str]:
        normalized_domain = self.normalize_domain(domain)
        cached = _DOMAIN_CACHE.get(normalized_domain)
        now = time.monotonic()
        if cached and cached.expires_at > now:
            return cached.organization_id

        custom_domain = await self.custom_domain_repository.get_by_domain(normalized_domain)
        if not custom_domain:
            return None

        organization_id = str(custom_domain.organization_id)
        _DOMAIN_CACHE[normalized_domain] = DomainCacheEntry(
            organization_id=organization_id,
            expires_at=now + DOMAIN_CACHE_TTL_SECONDS,
        )
        return organization_id

    async def _refresh_from_cloudflare(self, custom_domain: CustomDomain) -> None:
        cloudflare = CloudflareCustomHostnameService()
        result = await cloudflare.get_custom_hostname(custom_domain.cloudflare_hostname_id)
        status, raw_status, failure_reason = self._extract_status_details(result)
        custom_domain.status = status
        custom_domain.cloudflare_status = raw_status
        custom_domain.failure_reason = failure_reason
        custom_domain.last_checked_at = datetime.now(timezone.utc)
        await self.session.flush()
        await self.session.refresh(custom_domain)

    async def _require_org_access(self, organization_id: UUID, user_id: UUID) -> None:
        user = await self.user_repository.get_by_id(str(user_id))
        if not user:
            raise ValueError(f"User with ID {user_id} not found")

        organization = await self.organization_repository.get_by_id(organization_id)
        if not organization:
            raise ValueError("Organization not found")

        is_member = await self.organization_members_repository.is_user_organization_member(
            user_id=str(user_id),
            organization_id=str(organization_id),
        )
        if not is_member:
            raise ValueError("User does not have access to this organization")

    async def _require_org_admin(self, organization_id: UUID, user_id: UUID) -> None:
        await self._require_org_access(organization_id, user_id)
        role = await self.organization_members_repository.get_user_role_in_organization(
            user_id=str(user_id),
            organization_id=str(organization_id),
        )
        if role not in {"admin", "owner"}:
            raise ValueError("User does not have admin access to this organization")

    @staticmethod
    def _extract_status_details(result: dict) -> tuple[str, Optional[str], Optional[str]]:
        cloudflare_status = (result.get("status") or "").strip().lower() or None
        ssl = result.get("ssl") or {}
        ssl_status = (ssl.get("status") or "").strip().lower()
        verification_errors = result.get("verification_errors") or []

        failure_statuses = {
            "deleted",
            "moved",
            "pending_blocked",
            "blocked",
            "test_failed",
        }
        active_statuses = {"active", "active_redeploying"}

        if cloudflare_status in active_statuses and ssl_status in {"", "active"}:
            status = "active"
        elif cloudflare_status in failure_statuses or verification_errors:
            status = "failed"
        else:
            status = "pending"

        failure_reason: Optional[str] = None
        if verification_errors:
            failure_reason = "; ".join(str(error) for error in verification_errors if error)
        elif status == "failed":
            if cloudflare_status:
                failure_reason = f"Cloudflare status: {cloudflare_status}"
            elif ssl_status:
                failure_reason = f"Cloudflare SSL status: {ssl_status}"

        raw_status = cloudflare_status or ssl_status or None
        return status, raw_status, failure_reason

    @staticmethod
    def _should_refresh(custom_domain: CustomDomain, force_refresh: bool) -> bool:
        if force_refresh:
            return True
        if custom_domain.status == "active":
            return False
        if custom_domain.last_checked_at is None:
            return True
        return custom_domain.last_checked_at <= datetime.now(timezone.utc) - STATUS_REFRESH_TTL

    @staticmethod
    def _serialize(custom_domain: Optional[CustomDomain]) -> Optional[dict]:
        if not custom_domain:
            return None
        return {
            "domain": custom_domain.domain,
            "status": custom_domain.status,
            "cloudflare_status": custom_domain.cloudflare_status,
            "failure_reason": custom_domain.failure_reason,
            "last_checked_at": custom_domain.last_checked_at.isoformat() if custom_domain.last_checked_at else None,
            "created_at": custom_domain.created_at.isoformat() if custom_domain.created_at else None,
            "updated_at": custom_domain.updated_at.isoformat() if custom_domain.updated_at else None,
        }

    @staticmethod
    def _invalidate_domain_cache(domain: str) -> None:
        _DOMAIN_CACHE.pop(domain, None)
