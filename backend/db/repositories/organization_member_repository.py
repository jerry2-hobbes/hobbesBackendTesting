"""
Organization Member repository with membership-specific operations.
"""

from typing import List, Optional, Dict, Any
from sqlalchemy import select, and_, delete
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.organization_member import OrganizationMember
from ..models.organization import Organization
from ..models.user import User

class OrganizationMemberRepository(BaseRepository[OrganizationMember]):
    """Repository for Organization Member operations."""
    
    def __init__(self, session):
        super().__init__(session, OrganizationMember)
    
    async def add_user_to_organization(
        self,
        user_id: str,
        organization_id: str,
        role: str = "member"
    ) -> OrganizationMember:
        """Add a user to an organization with a specific role."""
        membership_data = {
            "user_id": user_id,
            "organization_id": organization_id,
            "role": role
        }
        
        membership = OrganizationMember(**membership_data)
        self.session.add(membership)
        await self.session.commit()
        await self.session.refresh(membership)
        return membership
    
    async def remove_user_from_organization(
        self,
        user_id: str,
        organization_id: str
    ) -> bool:
        """Remove a user from an organization."""
        try:
            result = await self.session.execute(
                delete(OrganizationMember)
                .where(
                    and_(
                        OrganizationMember.user_id == user_id,
                        OrganizationMember.organization_id == organization_id
                    )
                )
            )
            await self.session.commit()
            return result.rowcount > 0
        except Exception as e:
            await self.session.rollback()
            raise e
    
    async def get_user_organizations(self, user_id: str) -> List[OrganizationMember]:
        """Get all organizations a user belongs to."""
        stmt = (
            select(OrganizationMember)
            .where(OrganizationMember.user_id == user_id)
            .options(selectinload(OrganizationMember.organization))
            .order_by(OrganizationMember.joined_at.desc())
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_user_role_in_organization(
        self,
        user_id: str,
        organization_id: str
    ) -> Optional[str]:
        """Get a user's role in a specific organization."""
        membership = await self.find_one({
            "user_id": user_id,
            "organization_id": organization_id
        })
        
        return membership.role if membership else None
    
    async def is_user_organization_member(
        self,
        user_id: str,
        organization_id: str
    ) -> bool:
        """Check if a user is a member of an organization."""
        membership = await self.find_one({
            "user_id": user_id,
            "organization_id": organization_id
        })
        
        return membership is not None
    
    async def update_user_organization_role(
        self,
        user_id: str,
        organization_id: str,
        role: str
    ) -> Optional[OrganizationMember]:
        """Update a user's role in an organization."""
        membership = await self.find_one({
            "user_id": user_id,
            "organization_id": organization_id
        })
        
        if not membership:
            return None
        
        membership.role = role
        await self.session.commit()
        await self.session.refresh(membership)
        return membership
    
    async def get_organization_members(
        self,
        organization_id: str,
        limit: int = 50,
        offset: int = 0
    ) -> List[OrganizationMember]:
        """Get all members of an organization."""
        stmt = (
            select(OrganizationMember)
            .where(OrganizationMember.organization_id == organization_id)
            .options(selectinload(OrganizationMember.user))
            .order_by(OrganizationMember.joined_at.desc())
            .limit(limit)
            .offset(offset)
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_users_in_organization_by_ids(
        self,
        organization_id: str,
        user_ids: List[str]
    ) -> List[OrganizationMember]:
        """Get specific users in an organization by their IDs."""
        if not user_ids:
            return []
        
        stmt = (
            select(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.organization_id == organization_id,
                    OrganizationMember.user_id.in_(user_ids)
                )
            )
            .options(selectinload(OrganizationMember.user))
            .order_by(OrganizationMember.joined_at.desc())
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_organization_member_count(self, organization_id: str) -> int:
        """Get the total number of members in an organization."""
        stmt = select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id
        )
        result = await self.session.execute(stmt)
        return len(result.scalars().all())