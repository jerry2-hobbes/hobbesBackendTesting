"""
Authentication repositories for user and organization management.
"""

from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional
from uuid import UUID, uuid4
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, and_
from sqlalchemy.orm import selectinload
from common.uuid_utils import UUIDUtils
from db.repositories.base_repository import BaseRepository
from db.models.user import User
from db.models.organization import Organization
from db.models.organization_member import OrganizationMember
from db.models.organization_invitation import OrganizationInvitation
import secrets
import string


class UserRepository(BaseRepository[User]):
    """Repository for user operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, User)
    
    async def get_by_email(self, email: str) -> Optional[User]:
        """Get user by email."""
        result = await self.session.execute(
            select(User).where(User.email == email.lower())
        )
        return result.scalar_one_or_none()
    
    async def get_by_firebase_uid(self, firebase_uid: str) -> Optional[User]:
        """Get user by Firebase UID."""
        result = await self.session.execute(
            select(User).where(User.firebase_uid == firebase_uid)
        )
        return result.scalar_one_or_none()
    
    async def create_user(self, user_data: Dict[str, Any]) -> User:
        """Create a new user."""
        user = User(**user_data)
        self.session.add(user)
        await self.session.commit()
        await self.session.refresh(user)
        return user
    
    async def update_user(self, user_id: UUID, updates: Dict[str, Any]) -> Optional[User]:
        """Update user information."""
        updates['updated_at'] = datetime.now(timezone.utc)
        await self.session.execute(
            update(User).where(User.id == user_id).values(**updates)
        )
        await self.session.commit()
        return await self.get_by_id(str(user_id))
    
    async def get_user_with_organizations(self, user_id: UUID) -> Optional[User]:
        """Get user with their organization memberships."""
        result = await self.session.execute(
            select(User)
            .options(selectinload(User.organization_memberships))
            .where(User.id == user_id)
        )
        return result.scalar_one_or_none()
    
    async def email_exists(self, email: str) -> bool:
        """Check if email already exists."""
        result = await self.session.execute(
            select(User.id).where(User.email == email.lower())
        )
        return result.scalar_one_or_none() is not None
    
    async def firebase_uid_exists(self, firebase_uid: str) -> bool:
        """Check if Firebase UID already exists."""
        result = await self.session.execute(
            select(User.id).where(User.firebase_uid == firebase_uid)
        )
        return result.scalar_one_or_none() is not None
    
    async def get_by_uid(self, uid: str) -> Optional[User]:
        """Get user by UID (Firebase/Supabase UID) - Firestore compatible."""
        result = await self.session.execute(
            select(User).where(User.firebase_uid == uid)
        )
        return result.scalar_one_or_none()
    
    async def get_by_id_or_uid(self, user_id: str) -> Optional[User]:
        user = None
        isUUID = UUIDUtils.is_valid_uuid(user_id)
        if isUUID:
            user = await self.get_by_id(user_id)
        else:
            user = await self.get_by_uid(user_id)
        return user
    
    async def create_or_update_user(self, user_data: Dict[str, Any]) -> tuple[User, bool]:
        """Create or update user - Firestore compatible operation.
        
        Returns:
            tuple: (user, is_new_user)
        """
        uid = user_data.get('firebase_uid') or user_data.get('uid')
        if not uid:
            raise ValueError('UID is required for create or update operation')
        
        # Check if user already exists
        existing_user = await self.get_by_uid(uid)
        
        if existing_user:
            # Update existing user with new data
            update_data = {k: v for k, v in user_data.items() 
                         if k not in ['id', 'firebase_uid', 'uid', 'created_at']}
            if update_data:
                update_data['updated_at'] = datetime.now(timezone.utc)
                await self.session.execute(
                    update(User).where(User.firebase_uid == uid).values(**update_data)
                )
                await self.session.commit()
                await self.session.refresh(existing_user)
            return existing_user, False
        else:
            # Create new user
            # Detect timezone if not provided
            if 'timezone' not in user_data:
                user_data['timezone'] = 'UTC'  # Default timezone
            
            # Ensure firebase_uid is set
            if 'uid' in user_data and 'firebase_uid' not in user_data:
                user_data['firebase_uid'] = user_data['uid']
            
            new_user = User(**user_data)
            self.session.add(new_user)
            await self.session.commit()
            await self.session.refresh(new_user)
            return new_user, True
    
    async def update_user_document(self, uid: str, updates: Dict[str, Any]) -> Optional[User]:
        """Update specific fields in user document - Firestore compatible."""
        if not updates:
            return await self.get_by_uid(uid)
        
        # Add updated timestamp
        updates['updated_at'] = datetime.now(timezone.utc)
        
        await self.session.execute(
            update(User).where(User.firebase_uid == uid).values(**updates)
        )
        await self.session.commit()
        return await self.get_by_uid(uid)
    
    async def delete_user_data(self, uid: str) -> bool:
        """Delete user data - Firestore compatible."""
        user = await self.get_by_uid(uid)
        if not user:
            return False
        
        await self.session.execute(
            delete(User).where(User.firebase_uid == uid)
        )
        await self.session.commit()
        return True
    
    async def get_user_knowledge_sources(self, user_id: UUID) -> List:
        """Get user's knowledge sources - Firestore compatible."""
        # Import here to avoid circular imports
        from db.models.knowledge_source import KnowledgeSource
        
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.user_id == user_id)
        )
        return result.scalars().all()
    


class OrganizationRepository(BaseRepository[Organization]):
    """Repository for organization operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, Organization)
    
    async def create_organization(self, org_data: Dict[str, Any]) -> Organization:
        """Create a new organization."""
        # Generate legacy firestore ID for compatibility
        org_data['legacy_firestore_id'] = str(uuid4())
        org = Organization(**org_data)
        self.session.add(org)
        await self.session.commit()
        await self.session.refresh(org)
        return org
    
    async def get_user_organizations(self, user_id: UUID) -> List[Organization]:
        """Get all organizations a user belongs to."""
        result = await self.session.execute(
            select(Organization)
            .join(OrganizationMember)
            .where(OrganizationMember.user_id == user_id)
            .order_by(Organization.created_at.desc())
        )
        return result.scalars().all()
    
    async def get_organization_with_members(self, org_id: UUID) -> Optional[Organization]:
        """Get organization with its members."""
        result = await self.session.execute(
            select(Organization)
            .options(selectinload(Organization.members))
            .where(Organization.id == org_id)
        )
        return result.scalar_one_or_none()
    
    async def get_organization_member_count(self, org_id: UUID) -> int:
        """Get the count of members in an organization."""
        result = await self.session.execute(
            select(OrganizationMember).where(OrganizationMember.organization_id == org_id)
        )
        return len(result.scalars().all())
    
    async def user_is_organization_member(self, user_id: UUID, org_id: UUID) -> bool:
        """Check if user is a member of organization."""
        result = await self.session.execute(
            select(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.organization_id == org_id
                )
            )
        )
        return result.scalar_one_or_none() is not None
    
    async def get_user_role_in_organization(self, user_id: UUID, org_id: UUID) -> Optional[str]:
        """Get user's role in organization."""
        result = await self.session.execute(
            select(OrganizationMember.role)
            .where(
                and_(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.organization_id == org_id
                )
            )
        )
        role = result.scalar_one_or_none()
        return role


class OrganizationMemberRepository(BaseRepository[OrganizationMember]):
    """Repository for organization member operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, OrganizationMember)
    
    async def add_member(self, org_id: UUID, user_id: UUID, role: str) -> OrganizationMember:
        """Add a member to an organization."""
        member = OrganizationMember(
            organization_id=org_id,
            user_id=user_id,
            role=role
        )
        self.session.add(member)
        await self.session.commit()
        await self.session.refresh(member)
        return member
    
    async def get_organization_members(self, org_id: UUID) -> List[Dict[str, Any]]:
        """Get all members of an organization with user details."""
        result = await self.session.execute(
            select(OrganizationMember, User)
            .join(User, OrganizationMember.user_id == User.id)
            .where(OrganizationMember.organization_id == org_id)
            .order_by(OrganizationMember.joined_at.desc())
        )
        
        members = []
        for member, user in result.fetchall():
            member_dict = member.to_dict()
            member_dict.update({
                'user_email': user.email,
                'user_display_name': user.display_name,
                'user_photo_url': user.photo_url
            })
            members.append(member_dict)
        
        return members
    
    async def get_member_by_user_and_org(self, user_id: UUID, org_id: UUID) -> Optional[OrganizationMember]:
        """Get specific member record."""
        result = await self.session.execute(
            select(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.organization_id == org_id
                )
            )
        )
        return result.scalar_one_or_none()
    
    async def update_member_role(self, user_id: UUID, org_id: UUID, role: str) -> Optional[OrganizationMember]:
        """Update a member's role."""
        await self.session.execute(
            update(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.organization_id == org_id
                )
            )
            .values(role=role)
        )
        await self.session.commit()
        return await self.get_member_by_user_and_org(user_id, org_id)
    
    async def remove_member(self, user_id: UUID, org_id: UUID) -> bool:
        """Remove a member from organization."""
        result = await self.session.execute(
            delete(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.organization_id == org_id
                )
            )
        )
        await self.session.commit()
        return result.rowcount > 0
    
    async def count_admins_in_organization(self, org_id: UUID) -> int:
        """Count admin members in an organization."""
        result = await self.session.execute(
            select(OrganizationMember)
            .where(
                and_(
                    OrganizationMember.organization_id == org_id,
                    OrganizationMember.role == 'admin'
                )
            )
        )
        return len(result.scalars().all())
    
    async def get_user_memberships(self, user_id: UUID) -> List[Dict[str, Any]]:
        """Get all organization memberships for a user."""
        result = await self.session.execute(
            select(OrganizationMember, Organization)
            .join(Organization, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user_id)
            .order_by(OrganizationMember.joined_at.desc())
        )
        
        memberships = []
        for member, org in result.fetchall():
            membership_dict = member.to_dict()
            membership_dict.update({
                'organization_name': org.name,
                'organization_legacy_id': org.legacy_firestore_id
            })
            memberships.append(membership_dict)
        
        return memberships


class OrganizationInvitationRepository(BaseRepository[OrganizationInvitation]):
    """Repository for organization invitation operations."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, OrganizationInvitation)
    
    def _generate_invitation_token(self) -> str:
        """Generate a secure invitation token."""
        return ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(64))
    
    async def create_invitation(self, org_id: UUID, email: str, role: str, invited_by: UUID) -> OrganizationInvitation:
        """Create a new invitation."""
        token = self._generate_invitation_token()
        expires_at = datetime.now(timezone.utc) + timedelta(days=7)  # 7 days expiry
        
        invitation = OrganizationInvitation(
            organization_id=org_id,
            email=email.lower(),
            role=role,
            invited_by=invited_by,
            token=token,
            expires_at=expires_at
        )
        
        self.session.add(invitation)
        await self.session.commit()
        await self.session.refresh(invitation)
        return invitation
    
    async def get_organization_invitations(self, org_id: UUID) -> List[Dict[str, Any]]:
        """Get all pending invitations for an organization."""
        result = await self.session.execute(
            select(OrganizationInvitation, Organization, User)
            .join(Organization, OrganizationInvitation.organization_id == Organization.id)
            .outerjoin(User, OrganizationInvitation.invited_by == User.id)
            .where(
                and_(
                    OrganizationInvitation.organization_id == org_id,
                    OrganizationInvitation.status == 'pending'
                )
            )
            .order_by(OrganizationInvitation.invited_at.desc())
        )
        
        invitations = []
        for invitation, org, inviter in result.fetchall():
            invitation_dict = invitation.to_dict()
            invitation_dict.update({
                'organization_name': org.name,
                'invited_by_display_name': inviter.display_name if inviter else None,
                'invited_by_email': inviter.email if inviter else None
            })
            invitations.append(invitation_dict)
        
        return invitations
    
    async def get_invitation_by_token(self, token: str) -> Optional[OrganizationInvitation]:
        """Get invitation by token."""
        result = await self.session.execute(
            select(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.token == token,
                    OrganizationInvitation.status == 'pending',
                    OrganizationInvitation.expires_at > datetime.now(timezone.utc)
                )
            )
        )
        return result.scalar_one_or_none()
    
    async def get_pending_invitation_by_email(self, email: str) -> Optional[OrganizationInvitation]:
        """Get most recent pending invitation by email."""
        result = await self.session.execute(
            select(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.email == email.lower(),
                    OrganizationInvitation.status == 'pending',
                    OrganizationInvitation.expires_at > datetime.now(timezone.utc)
                )
            )
            .order_by(OrganizationInvitation.invited_at.desc())
            .limit(1)
        )
        return result.scalars().first()
    
    async def accept_invitation(self, invitation_id: UUID) -> Optional[OrganizationInvitation]:
        """Accept an invitation."""
        await self.session.execute(
            update(OrganizationInvitation)
            .where(OrganizationInvitation.id == invitation_id)
            .values(
                status='accepted',
                accepted_at=datetime.now(timezone.utc)
            )
        )
        await self.session.commit()
        return await self.get_by_id(str(invitation_id))
    
    async def revoke_invitation(self, invitation_id: UUID) -> bool:
        """Revoke an invitation."""
        result = await self.session.execute(
            delete(OrganizationInvitation)
            .where(OrganizationInvitation.id == invitation_id)
        )
        await self.session.commit()
        return result.rowcount > 0
    
    async def revoke_invitation_by_email(self, org_id: UUID, email: str) -> bool:
        """Revoke invitation by email."""
        result = await self.session.execute(
            delete(OrganizationInvitation)
            .where(
                and_(
                    OrganizationInvitation.organization_id == org_id,
                    OrganizationInvitation.email == email.lower(),
                    OrganizationInvitation.status == 'pending'
                )
            )
        )
        await self.session.commit()
        return result.rowcount > 0
    
    async def validate_invitation_token(self, token: str) -> Dict[str, Any]:
        """Validate invitation token and return details."""
        invitation = await self.get_invitation_by_token(token)
        
        if not invitation:
            return {"valid": False, "invitation": None}
        
        # Get organization and inviter details
        result = await self.session.execute(
            select(Organization, User)
            .outerjoin(User, invitation.invited_by == User.id)
            .where(Organization.id == invitation.organization_id)
        )
        
        org, inviter = result.fetchone() or (None, None)
        
        invitation_dict = invitation.to_dict()
        if org:
            invitation_dict['organization_name'] = org.name
        if inviter:
            invitation_dict.update({
                'invited_by_display_name': inviter.display_name,
                'invited_by_email': inviter.email
            })
        
        return {
            "valid": True,
            "invitation": invitation_dict
        }


class ExtensionAuthTokenRepository(BaseRepository):
    """Repository for Chrome extension authentication tokens."""
    
    def __init__(self, session: AsyncSession):
        from db.models.extension_auth_token import ExtensionAuthToken
        super().__init__(session, ExtensionAuthToken)
        self.ExtensionAuthToken = ExtensionAuthToken
    
    async def create_token(self, user_id: UUID, org_id: UUID) -> Dict[str, Any]:
        """Create an extension auth token."""
        expires_at = datetime.now().replace(tzinfo=None) + timedelta(minutes=5)  # 5 minutes expiry
        
        token = self.ExtensionAuthToken(
            user_id=user_id,
            organization_id=org_id,
            expires_at=expires_at,
            used=False
        )
        
        self.session.add(token)
        await self.session.commit()
        await self.session.refresh(token)
        
        return {
            "token_id": token.id,
            "user_id": token.user_id,
            "organization_id": token.organization_id,
            "expires_at": token.expires_at,
            "used": token.used,
            "created_at": token.created_at
        }
    
    async def consume_token(self, token_id: UUID) -> Optional[Dict[str, Any]]:
        """Consume an extension auth token."""        
        # Get token
        result = await self.session.execute(
            select(self.ExtensionAuthToken)
            .where(
                and_(
                    self.ExtensionAuthToken.id == token_id,
                    self.ExtensionAuthToken.used == False,
                    self.ExtensionAuthToken.expires_at > datetime.now().replace(tzinfo=None)
                )
            )
        )
        token = result.scalar_one_or_none()
        
        if not token:
            return None
        
        # Mark as used
        await self.session.execute(
            update(self.ExtensionAuthToken)
            .where(self.ExtensionAuthToken.id == token_id)
            .values(used=True)
        )
        await self.session.commit()
        
        return {
            "user_id": token.user_id,
            "organization_id": token.organization_id
        }