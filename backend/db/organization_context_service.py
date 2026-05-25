"""
Organization Context Service - Database operations for organization context and scraping data.
"""

import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
from .repositories.organization_repository import OrganizationRepository
from .repositories.company_profile_repository import CompanyProfileRepository
from .models.organization_scraping_metadata import OrganizationScrapingMetadata
from .models.organization_scraped_url import OrganizationScrapedUrl
from .postgres.postgres_session import get_postgres_session

logger = logging.getLogger(__name__)

class OrganizationContextService:
    """Service for managing organization context and scraping data."""
    
    def __init__(self, session: Optional[AsyncSession] = None):
        self.session = session
        self._org_repo = None
        self._company_profile_repo = None
    
    async def _get_repositories(self):
        """Initialize repositories with database session."""
        if not self.session:
            self.session = await get_postgres_session()
        
        if not self._org_repo:
            self._org_repo = OrganizationRepository(self.session)
            self._company_profile_repo = CompanyProfileRepository(self.session)
    
    async def update_user_company_context(
        self, 
        organization_id: str, 
        context_data: Dict[str, Any],
        scraping_metadata: Dict[str, Any]
    ) -> bool:
        """
        Update organization company context from scraped data.
        
        Args:
            organization_id: Organization UUID
            context_data: Extracted company context data
            scraping_metadata: Metadata about the scraping operation
            
        Returns:
            True if successful, False otherwise
        """
        try:
            await self._get_repositories()
            
            # Get organization by ID (assuming organization_id is the UUID)
            organization = await self._org_repo.get_by_id(organization_id)
            if not organization:
                logger.error(f"Organization not found: {organization_id}")
                return False
            
            # Prepare company profile data from context
            company_profile_data = {
                "company_name": context_data.get("company_name", ""),
                "product": context_data.get("product", ""),
                "summary": context_data.get("summary", ""),
                "tone_guide": context_data.get("tone_guide", ""),
                "help_center_url": context_data.get("help_center_url", "")
            }
            
            # Extract key features if present
            if "key_features" in context_data:
                company_profile_data["key_features"] = [
                    {"feature_text": feature} for feature in context_data["key_features"]
                ]
            
            # Create or update company profile
            company_profile = await self._company_profile_repo.create_or_update_company_profile(
                organization_id, 
                company_profile_data
            )
            
            # Handle scraping metadata
            await self._update_scraping_metadata(
                organization_id, 
                scraping_metadata
            )
            
            logger.info(f"Successfully updated company context for organization: {organization_id}")
            return True
            
        except Exception as e:
            logger.error(f"Error updating company context for {organization_id}: {e}")
            await self.session.rollback() if self.session else None
            return False
    
    async def _update_scraping_metadata(
        self, 
        organization_id: str, 
        scraping_metadata: Dict[str, Any]
    ) -> None:
        """Update scraping metadata for an organization."""
        try:
            # Create new scraping metadata entry
            scraped_at = datetime.now(timezone.utc)
            if scraping_metadata.get("scrapedAt"):
                # Handle Firestore SERVER_TIMESTAMP if passed
                scraped_at = datetime.now(timezone.utc)
            
            metadata_record = OrganizationScrapingMetadata(
                organization_id=organization_id,
                scraped_at=scraped_at,
                total_pages_scraped=scraping_metadata.get("totalPagesScraped", 0)
            )
            
            self.session.add(metadata_record)
            await self.session.flush()  # Get the ID
            
            # Add scraped URLs
            original_urls = scraping_metadata.get("originalUrls", [])
            for url in original_urls:
                scraped_url = OrganizationScrapedUrl(
                    scraping_metadata_id=metadata_record.id,
                    url=str(url)
                )
                self.session.add(scraped_url)
            
            await self.session.commit()
            
        except Exception as e:
            logger.error(f"Error updating scraping metadata for {organization_id}: {e}")
            await self.session.rollback()
            raise
    
    async def get_organization_context(
        self, 
        organization_id: str
    ) -> Optional[Dict[str, Any]]:
        """
        Get organization context including company profile and scraping metadata.
        
        Args:
            organization_id: Organization UUID
            
        Returns:
            Dictionary containing organization context or None if not found
        """
        try:
            await self._get_repositories()
            
            # Get organization
            organization = await self._org_repo.get_by_id(organization_id)
            if not organization:
                return None
            
            # Get company profile
            company_profile = await self._company_profile_repo.get_by_organization_id(organization_id)
            
            # Get latest scraping metadata
            latest_scraping_result = await self.session.execute(
                select(OrganizationScrapingMetadata)
                .where(OrganizationScrapingMetadata.organization_id == organization_id)
                .order_by(desc(OrganizationScrapingMetadata.scraped_at))
                .limit(1)
            )
            scraping_data = latest_scraping_result.scalar_one_or_none()
            
            context = {
                "organization": organization.to_dict(),
                "company_profile": company_profile.to_dict() if company_profile else None,
                "scraping_metadata": scraping_data.to_dict() if scraping_data else None
            }
            
            return context
            
        except Exception as e:
            logger.error(f"Error getting organization context for {organization_id}: {e}")
            return None
    
    async def close(self):
        """Close database session if managed by this service."""
        if self.session:
            await self.session.close()

# Create a global instance
organization_context_service = OrganizationContextService()