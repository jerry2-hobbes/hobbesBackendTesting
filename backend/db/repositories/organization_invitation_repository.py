"""
Organization Invitation repository with invitation-specific operations.
"""

import secrets
from datetime import datetime
from typing import List, Optional
from sqlalchemy import select, and_, update
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.organization_invitation import OrganizationInvitation


class OrganizationInvitationRepository(BaseRepository[OrganizationInvitation]):
    """Repository for Organization Invitation operations."""
    
    def __init__(self, session):
        super().__init__(session, OrganizationInvitation)
    
    async def get_by_organization_id(
        self,
        organization_id: str,
        status: Optional[str] = None
    ) -> List[OrganizationInvitation]:
        """Get all invitations for an organization, optionally filtered by status."""
        conditions = [OrganizationInvitation.organization_id == organization_id]
        
        if status:
            conditions.append(OrganizationInvitation.status == status)
        
        stmt = (
            select(OrganizationInvitation)
            .where(and_(*conditions))
            .options(selectinload(OrganizationInvitation.invited_by_user))
            .order_by(OrganizationInvitation.invited_at.desc())
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_by_organization_id_multi_status(
        self,
        organization_id: str,
        statuses: List[str]
    ) -> List[OrganizationInvitation]:
        """Get all invitations for an organization filtered by multiple statuses."""
        stmt = (
            select(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.organization_id == organization_id,
                    OrganizationInvitation.status.in_(statuses)
                )
            )
            .options(selectinload(OrganizationInvitation.invited_by_user))
            .order_by(OrganizationInvitation.invited_at.desc())
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_by_email(
        self,
        email: str,
        status: Optional[str] = "pending"
    ) -> List[OrganizationInvitation]:
        """Get all invitations for an email, optionally filtered by status."""
        conditions = [OrganizationInvitation.email == email.lower()]
        
        if status:
            conditions.append(OrganizationInvitation.status == status)
        
        stmt = (
            select(OrganizationInvitation)
            .where(and_(*conditions))
            .options(
                selectinload(OrganizationInvitation.organization),
                selectinload(OrganizationInvitation.invited_by_user)
            )
            .order_by(OrganizationInvitation.invited_at.desc())
        )
        
        result = await self.session.execute(stmt)
        return result.scalars().all()
    
    async def get_by_token(self, token: str) -> Optional[OrganizationInvitation]:
        """Get invitation by token with proper relationships loaded."""
        stmt = (
            select(OrganizationInvitation)
            .where(OrganizationInvitation.token == token)
            .options(
                selectinload(OrganizationInvitation.organization),
                selectinload(OrganizationInvitation.invited_by_user)
            )
        )
        
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def create_invitation(
        self,
        organization_id: str,
        email: str,
        role: str,
        invited_by: str,
        expires_at: Optional[datetime] = None
    ) -> OrganizationInvitation:
        """Create a new organization invitation."""
        # Generate a secure random token
        token = secrets.token_urlsafe(32)
        
        invitation_data = {
            "organization_id": organization_id,
            "email": email.lower(),
            "role": role,
            "invited_by": invited_by,
            "status": "pending",
            "token": token
        }
        
        if expires_at:
            invitation_data["expires_at"] = expires_at
        
        invitation = OrganizationInvitation(**invitation_data)
        self.session.add(invitation)
        await self.session.commit()
        await self.session.refresh(invitation)
        return invitation
    
    async def update_invitation_status(
        self,
        invitation_id: str,
        status: str,
        accepted_at: Optional[str] = None
    ) -> Optional[OrganizationInvitation]:
        """Update invitation status."""
        invitation = await self.get_by_id(invitation_id)
        if not invitation:
            return None
        
        invitation.status = status
        if accepted_at:
            invitation.accepted_at = accepted_at
        
        await self.session.commit()
        await self.session.refresh(invitation)
        return invitation
    
    async def delete_by_organization_and_email(
        self,
        organization_id: str,
        email: str
    ) -> bool:
        """Delete invitation by organization and email."""
        invitation = await self.find_one({
            "organization_id": organization_id,
            "email": email.lower()
        })
        
        if invitation:
            await self.session.delete(invitation)
            await self.session.commit()
            return True
        
        return False
    
    async def get_pending_invitation_by_email_and_org(
        self,
        email: str,
        organization_id: str
    ) -> Optional[OrganizationInvitation]:
        """Get most recent pending invitation by email and organization ID."""
        stmt = (
            select(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.email == email.lower(),
                    OrganizationInvitation.organization_id == organization_id,
                    OrganizationInvitation.status == "pending"
                )
            )
            .options(
                selectinload(OrganizationInvitation.organization),
                selectinload(OrganizationInvitation.invited_by_user)
            )
            .order_by(OrganizationInvitation.invited_at.desc())
            .limit(1)
        )

        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def cancel_active_invitations(
        self,
        organization_id: str,
        email: str
    ) -> int:
        """Cancel all active (pending or expired) invitations for a given email and organization."""
        stmt = (
            update(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.organization_id == organization_id,
                    OrganizationInvitation.email == email.lower(),
                    OrganizationInvitation.status.in_(["pending", "expired"])
                )
            )
            .values(status="cancelled")
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount
