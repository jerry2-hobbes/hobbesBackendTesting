"""
FastAPI router for company research endpoints.

Provides API for researching visitor companies to personalize demo experiences.
"""
from __future__ import annotations

import logging
import time
import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from voice_pipeline.core.models import VisitorCompanyContext
from services.exa_company_research_service import get_exa_company_research_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/research", tags=["research"])
EMAIL_CLASSIFICATION_TIMEOUT_SECONDS = 2.0

async def is_personal_or_disposable_domain(domain: str) -> bool:
    """Check if a domain is a personal or disposable email provider using the email_checker service."""
    from email_checker.service import validate_email as check_email

    result = await asyncio.wait_for(
        check_email(f"check@{domain}"),
        timeout=EMAIL_CLASSIFICATION_TIMEOUT_SECONDS,
    )
    return result.is_personal or result.is_disposable


class CompanyResearchRequest(BaseModel):
    """Request to research a company domain."""
    domain: str = Field(
        description="The company domain to research (e.g., 'acme.com')"
    )


class CompanyResearchResponse(BaseModel):
    """Response from company research."""
    success: bool = Field(
        description="Whether the research completed successfully"
    )
    company_context: Optional[VisitorCompanyContext] = Field(
        default=None,
        description="The extracted company context, if successful"
    )
    research_time_ms: int = Field(
        description="Time taken for research in milliseconds"
    )
    skipped: bool = Field(
        default=False,
        description="Whether research was skipped (e.g., personal email domain)"
    )
    skip_reason: Optional[str] = Field(
        default=None,
        description="Reason why research was skipped, if applicable"
    )


@router.post("/company", response_model=CompanyResearchResponse)
async def research_company(request: CompanyResearchRequest) -> CompanyResearchResponse:
    """
    Research a company from their domain/landing page.

    Uses Exa search to fetch and analyze company web context,
    extracting key information for demo personalization.

    Returns quickly for personal/disposable email domains (skipped).
    """
    start_time = time.time()
    domain = request.domain.lower().strip()

    # Skip personal/disposable email domains using the email_checker service
    try:
        if await is_personal_or_disposable_domain(domain):
            elapsed_ms = int((time.time() - start_time) * 1000)
            logger.info("Skipping research for personal/disposable domain: %s (%dms)", domain, elapsed_ms)
            return CompanyResearchResponse(
                success=True,
                company_context=None,
                research_time_ms=elapsed_ms,
                skipped=True,
                skip_reason="Personal or disposable email domain",
            )
    except Exception as exc:
        logger.warning("Email classification failed for %s, proceeding with research: %s", domain, exc)

    # Perform research
    try:
        exa_research = get_exa_company_research_service()
        result = await asyncio.to_thread(
            exa_research.research_company_from_domain,
            domain,
        )

        elapsed_ms = int((time.time() - start_time) * 1000)

        if result is None:
            logger.warning("Company research failed for %s after %dms", domain, elapsed_ms)
            return CompanyResearchResponse(
                success=False,
                company_context=None,
                research_time_ms=elapsed_ms,
                skipped=False,
            )

        company_context = VisitorCompanyContext(
            company_name=result.get("company_name", "Unknown"),
            what_they_do=result.get("what_they_do", "Not specified"),
            who_they_sell_to=result.get("who_they_sell_to", "Not specified"),
            industry=result.get("industry", "Not specified"),
            primary_users=result.get("primary_users"),
            product_type=result.get("product_type"),
            domain=domain,
            research_successful=True,
        )

        logger.info("Company research succeeded for %s: %s (%dms)", domain, company_context.company_name, elapsed_ms)

        return CompanyResearchResponse(
            success=True,
            company_context=company_context,
            research_time_ms=elapsed_ms,
            skipped=False,
        )

    except Exception as e:
        elapsed_ms = int((time.time() - start_time) * 1000)
        logger.error("Company research error for %s: %s", domain, e)
        return CompanyResearchResponse(
            success=False,
            company_context=None,
            research_time_ms=elapsed_ms,
            skipped=False,
        )
