"""
Company Profile repository with company profile-specific operations.
"""

from typing import Optional, Dict, Any, List
from .base_repository import BaseRepository
from ..models.company_profile import CompanyProfile
from ..models.company_key_feature import CompanyKeyFeature

class CompanyProfileRepository(BaseRepository[CompanyProfile]):
    """Repository for CompanyProfile operations."""
    
    def __init__(self, session):
        super().__init__(session, CompanyProfile)
    
    async def get_by_organization_id(self, organization_id: str) -> Optional[CompanyProfile]:
        """Get company profile by organization ID with key features."""
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload
        
        result = await self.session.execute(
            select(CompanyProfile)
            .where(CompanyProfile.organization_id == organization_id)
            .options(selectinload(CompanyProfile.key_features))
        )
        return result.scalar_one_or_none()
    
    async def create_or_update_company_profile(
        self, 
        organization_id: str, 
        company_data: Dict[str, Any]
    ) -> CompanyProfile:
        """Create or update company profile with key features."""
        # Extract key features if present
        key_features = company_data.pop("key_features", [])
        
        # Check if profile already exists
        existing_profile = await self.get_by_organization_id(organization_id)
        
        if existing_profile:
            # Update existing profile
            profile = await self.update(str(existing_profile.id), company_data)
        else:
            # Create new profile
            company_data["organization_id"] = organization_id
            profile_instance = CompanyProfile(**company_data)
            profile = await self.create(profile_instance)
        
        # Handle key features
        if key_features:
            await self._update_key_features(str(profile.id), key_features)
        
        return profile
    
    async def _update_key_features(self, company_profile_id: str, key_features: List[str]) -> None:
        """Update key features for a company profile."""
        from sqlalchemy import delete
        
        # Delete existing key features
        await self.session.execute(
            delete(CompanyKeyFeature).where(
                CompanyKeyFeature.company_profile_id == company_profile_id
            )
        )
        
        # Create new key features
        for index, feature in enumerate(key_features):
            key_feature = CompanyKeyFeature(
                company_profile_id=company_profile_id,
                feature_text=feature['feature_text'],
                display_order=index + 1
            )
            self.session.add(key_feature)
        
        await self.session.commit()