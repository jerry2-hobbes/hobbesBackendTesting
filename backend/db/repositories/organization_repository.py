"""
Organization repository with organization-specific operations.
"""

from typing import Optional, Dict, Any
from .base_repository import BaseRepository
from ..models.organization import Organization

class OrganizationRepository(BaseRepository[Organization]):
    """Repository for Organization operations."""
    
    def __init__(self, session):
        super().__init__(session, Organization)
    
    async def get_by_client_key(self, client_key: str) -> Optional[Organization]:
        """Get organization by client key."""
        return await self.find_one({"client_key": client_key})
    
    async def get_by_name(self, name: str) -> Optional[Organization]:
        """Get organization by name."""
        return await self.find_one({"name": name})
    
    async def get_by_legacy_firestore_id(self, legacy_firestore_id: str) -> Optional[Organization]:
        """Get organization by legacy Firestore ID."""
        return await self.find_one({"legacy_firestore_id": legacy_firestore_id})
    
    async def create_organization(self, org_data: Dict[str, Any]) -> Organization:
        """Create a new organization."""
        organization = Organization(**org_data)
        return await self.create(organization)
    
    async def update_organization(self, org_id: str, update_data: Dict[str, Any]) -> Optional[Organization]:
        """Update organization with provided data."""
        return await self.update(org_id, update_data)
    
    async def delete_organization(self, org_id: str) -> bool:
        """Delete organization by ID."""
        return await self.delete(org_id) 