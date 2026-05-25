"""
Hyperspell Credential repository for database operations.
"""

from typing import Optional, Dict
from datetime import datetime, timezone
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.hyperspell_credential import HyperspellCredential


class HyperspellCredentialRepository(BaseRepository[HyperspellCredential]):
    """Repository for Hyperspell Credential operations."""
    
    def __init__(self, session):
        super().__init__(session, HyperspellCredential)
    
    async def get_by_organization_id(self, organization_id: str) -> Optional[HyperspellCredential]:
        """Get hyperspell credential by organization ID."""
        stmt = select(HyperspellCredential).where(
            HyperspellCredential.organization_id == organization_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def create_or_update_credential(
        self,
        organization_id: str,
        user_token: str,
        token_expires_at: Optional[datetime] = None
    ) -> HyperspellCredential:
        """Create or update hyperspell credential for organization."""
        # Check if credential already exists
        existing_credential = await self.get_by_organization_id(organization_id)
        
        if existing_credential:
            # Update existing credential
            existing_credential.user_token = user_token
            existing_credential.token_expires_at = token_expires_at
            existing_credential.updated_at = datetime.now(timezone.utc)
            
            await self.session.commit()
            await self.session.refresh(existing_credential)
            return existing_credential
        else:
            # Create new credential
            credential_data = {
                "organization_id": organization_id,
                "user_token": user_token,
                "token_expires_at": token_expires_at
            }
            
            credential = HyperspellCredential(**credential_data)
            self.session.add(credential)
            await self.session.commit()
            await self.session.refresh(credential)
            return credential
    
    async def delete_by_organization_id(self, organization_id: str) -> bool:
        """Delete hyperspell credential by organization ID."""
        credential = await self.get_by_organization_id(organization_id)
        
        if credential:
            await self.session.delete(credential)
            await self.session.commit()
            return True
        
        return False
    
    async def get_knowledge_source_weight(self, organization_id: str, knowledge_source_id: str) -> Optional[float]:
        """Get weight for a specific knowledge source from hyperspell credential weights JSON."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential or not credential.weights:
            return None
        
        weights = credential.weights if isinstance(credential.weights, dict) else {}
        return weights.get(knowledge_source_id)
    
    async def set_knowledge_source_weight(self, organization_id: str, knowledge_source_id: str, weight: float) -> bool:
        """Set weight for a specific knowledge source in hyperspell credential weights JSON."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential:
            # Create credential if it doesn't exist
            credential = await self.create_or_update_credential(organization_id, "", None)
        
        # Initialize weights if it doesn't exist
        weights = credential.weights if isinstance(credential.weights, dict) else {}
        weights[knowledge_source_id] = weight
        
        # Update the credential
        credential.weights = weights
        credential.updated_at = datetime.now(timezone.utc)
        
        await self.session.commit()
        await self.session.refresh(credential)
        return True
    
    async def set_knowledge_sources_weights_bulk(self, organization_id: str, weights_dict: Dict[str, float]) -> bool:
        """Set weights for multiple knowledge sources in a single transaction."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential:
            # Create credential if it doesn't exist
            credential = await self.create_or_update_credential(organization_id, "", None)
        
        # Get existing weights or initialize empty dict
        existing_weights = credential.weights if isinstance(credential.weights, dict) else {}
        
        # Update with new weights
        existing_weights.update(weights_dict)
        
        # Update the credential
        credential.weights = existing_weights
        credential.updated_at = datetime.now(timezone.utc)
        
        await self.session.commit()
        await self.session.refresh(credential)
        return True
    
    async def remove_knowledge_source_weight(self, organization_id: str, knowledge_source_id: str) -> bool:
        """Remove weight for a specific knowledge source from hyperspell credential weights JSON."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential or not credential.weights:
            return True  # Nothing to remove
        
        weights = credential.weights if isinstance(credential.weights, dict) else {}
        if knowledge_source_id in weights:
            del weights[knowledge_source_id]
            
            # Update the credential
            credential.weights = weights
            credential.updated_at = datetime.now(timezone.utc)
            
            await self.session.commit()
            await self.session.refresh(credential)
        
        return True  # Weight didn't exist, so "removal" successful
    
    async def get_all_knowledge_source_weights(self, organization_id: str) -> Dict[str, float]:
        """Get all knowledge source weights for an organization."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential or not credential.weights:
            return {}
        
        return credential.weights if isinstance(credential.weights, dict) else {}
    
    async def update_weights_json(self, organization_id: str, weights_json: Dict[str, float]) -> bool:
        """Update the entire weights JSON field for an organization."""
        credential = await self.get_by_organization_id(organization_id)
        if not credential:
            # Create credential if it doesn't exist
            raise ValueError(f"There are no hyperspell credentials for organization {organization_id}")
        
        # Update the weights field
        credential.weights = weights_json
        credential.updated_at = datetime.now(timezone.utc)
        
        await self.session.commit()
        await self.session.refresh(credential)
        return True