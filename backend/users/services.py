"""
User service with CRUD operations - Firestore compatible.
"""

import calendar
import json
import logging
from collections import namedtuple
from datetime import datetime, timedelta, timezone as tz
from typing import Dict, Any, List, Optional, Tuple
from uuid import UUID

from fastapi import UploadFile, HTTPException
from sqlalchemy import select, func, and_, case
from sqlalchemy.ext.asyncio import AsyncSession

from auth.repositories import UserRepository
from auth.supabase_auth import SupabaseAuthService
from db.models.session_recording import SessionRecording
from db.models.session_insights import SessionInsights
from db.models.user import User
from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.session_recording_repository import SessionRecordingRepository
from services.storage_service import storage_service
from .schemas import (
    UserCreate, UserUpdate, UserResponse, UserCreateOrUpdateRequest,
    UserCreateOrUpdateResponse, UserDocumentUpdateRequest, UserDeleteResponse,
    PasswordChangeRequest, PasswordChangeResponse, ProfilePictureUploadResponse,
    UserOrganizationsResponse, UserOrganizationMembershipResponse, OrganizationInfo,
    UserRoleResponse, MembershipStatusResponse
)


class UserNotFoundError(Exception):
    """Raised when a user is not found."""
    pass


class OrganizationNotFoundError(Exception):
    """Raised when an organization is not found."""
    pass


class InvalidPasswordError(Exception):
    """Raised when password validation fails."""
    pass


class UserOperationError(Exception):
    """Raised when a user operation fails."""
    pass


logger = logging.getLogger(__name__)


class UserService:
    """Service for user CRUD operations - Firestore compatible."""
    
    def __init__(self, session: AsyncSession):
        self.session = session
        self.user_repository = UserRepository(session)
        self.session_recording_repository = SessionRecordingRepository(session)
        self.organization_repository = OrganizationRepository(session)
        self.organization_member_repository = OrganizationMemberRepository(session)
    
    async def create_or_update_user(
        self, 
        request: UserCreateOrUpdateRequest
    ) -> UserCreateOrUpdateResponse:
        """Create or update user - Firestore compatible."""
        # Prepare user data
        user_data = {
            'firebase_uid': request.uid,
            'email': request.email,
            'display_name': request.display_name,
            'photo_url': request.photo_url
        }
        
        # Remove None values
        user_data = {k: v for k, v in user_data.items() if v is not None}
        
        user, is_new_user = await self.user_repository.create_or_update_user(user_data)
        
        user_response = UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
        
        return UserCreateOrUpdateResponse(
            user_data=user_response,
            is_new_user=is_new_user
        )
    
    async def get_user_data(self, user_id: str) -> Optional[UserResponse]:
        """Get user data by database ID."""
        user = await self.user_repository.get_by_id(user_id)
        if not user:
            return None
        
        return UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            #current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
    
    async def update_user_document(
        self, 
        user_id: str, 
        request: UserDocumentUpdateRequest
    ) -> Optional[UserResponse]:
        """Update specific fields in user document."""
        # Prepare update data
        update_data = {}
        if request.display_name is not None:
            update_data['display_name'] = request.display_name
        if request.photo_url is not None:
            update_data['photo_url'] = request.photo_url
        if request.timezone is not None:
            update_data['timezone'] = request.timezone
        if request.current_organization_id is not None:
            update_data['current_organization_id'] = request.current_organization_id
        if request.organizations is not None:
            # Convert organizations to dict if needed
            update_data['organizations'] = request.organizations
        
        if not update_data:
            # No updates to make
            return await self.get_user_data(user_id)

        user = await self.user_repository.update_user(UUID(user_id), update_data)
        if not user:
            return None
        
        return UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
    
    async def delete_user_data(self, user_id: str) -> UserDeleteResponse:
        """Delete user data."""
        # First check if user exists
        user = await self.user_repository.get_by_id(user_id)
        if not user:
            raise UserNotFoundError(f"User with ID {user_id} not found")

        # Delete the user
        success = await self.user_repository.delete_by_id(UUID(user_id))

        if not success:
            raise UserOperationError(f"Failed to delete user with ID {user_id}")
        
        return UserDeleteResponse(
            message="User data deleted successfully",
            deleted_uid=user_id
        )

    async def create_user(self, request: UserCreate) -> UserResponse:
        """Create a new user."""
        user_data = {
            'firebase_uid': request.uid,
            'email': request.email,
            'display_name': request.display_name,
            'photo_url': request.photo_url,
            'timezone': request.timezone or 'UTC',
            'current_organization_id': request.current_organization_id
        }
        
        # Remove None values
        user_data = {k: v for k, v in user_data.items() if v is not None}
        
        user = await self.user_repository.create_user(user_data)
        
        return UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
    
    async def update_user(self, uid: str, request: UserUpdate) -> Optional[UserResponse]:
        """Update user data."""
        user = await self.user_repository.get_by_id_or_uid(uid)
        if not user:
            raise UserNotFoundError(f"User with ID {uid} not found")
        
        # Prepare update data
        update_data = {}
        if request.email is not None:
            update_data['email'] = request.email
        if request.display_name is not None:
            update_data['display_name'] = request.display_name
        if request.photo_url is not None:
            update_data['photo_url'] = request.photo_url
        if request.timezone is not None:
            update_data['timezone'] = request.timezone
        if request.current_organization_id is not None:
            update_data['current_organization_id'] = request.current_organization_id
        
        if not update_data:
            # No updates to make
            return await self.get_user_data(uid)
        
        updated_user = await self.user_repository.update_user(user.id, update_data)
        if not updated_user:
            return None
        
        return UserResponse(
            id=str(updated_user.id),
            uid=updated_user.firebase_uid,
            email=updated_user.email or "",
            display_name=updated_user.display_name,
            photo_url=updated_user.photo_url,
            timezone=updated_user.timezone,
            current_organization_id=updated_user.current_organization_id,
            created_at=updated_user.created_at,
            updated_at=updated_user.updated_at
        )
    
    async def get_user_by_id(self, user_id: str) -> Optional[UserResponse]:
        """Get user by ID."""
        user = await self.user_repository.get_by_id(user_id)
        if not user:
            return None
        
        return UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
    
    async def get_user_by_email(self, email: str) -> Optional[UserResponse]:
        """Get user by email."""
        user = await self.user_repository.get_by_email(email)
        if not user:
            return None
        
        return UserResponse(
            id=str(user.id),
            uid=user.firebase_uid,
            email=user.email or "",
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            current_organization_id=user.current_organization_id,
            created_at=user.created_at,
            updated_at=user.updated_at
        )
    async def change_password(self, user_id: str, request: PasswordChangeRequest) -> PasswordChangeResponse:
        """Change user password via existing auth system."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(user_id)
        if not user:
            raise UserNotFoundError(f"User with ID {user_id} not found")

        if not user.email:
            raise InvalidPasswordError("User email is required for password change")

        # Basic password validation
        if len(request.new_password) < 8:
            raise InvalidPasswordError("New password must be at least 8 characters long")

        if request.current_password == request.new_password:
            raise InvalidPasswordError("New password must be different from current password")

        try:
            # Create auth service instance
            supabase_auth = SupabaseAuthService()

            # Step 1: Verify current password by attempting sign in
            try:
                auth_result = await supabase_auth.sign_in_with_email(
                    user.email,
                    request.current_password
                )

                if not auth_result or not auth_result.get("access_token"):
                    raise InvalidPasswordError("Invalid current password")

            except InvalidPasswordError:
                raise
            except Exception as e:
                if "Invalid" in str(e) or "credentials" in str(e).lower():
                    raise InvalidPasswordError("Invalid current password")
                raise

            # Step 2: Update password using both tokens
            success = await supabase_auth.update_password(
                auth_result["access_token"],
                request.new_password,
                refresh_token=auth_result["refresh_token"]
            )

            if not success:
                raise UserOperationError("Failed to update password")

            # Log successful password change for security auditing
            print(f"Password successfully changed for user ID: {user_id} (email: {user.email})")

            return PasswordChangeResponse(
                message="Password updated successfully"
            )

        except (UserNotFoundError, InvalidPasswordError, UserOperationError):
            # Re-raise our custom exceptions
            raise
        except Exception as e:
            # Handle unexpected errors
            raise UserOperationError(f"Password change failed: {str(e)}")
    
    async def upload_profile_picture(self, user_id: str, file: UploadFile) -> ProfilePictureUploadResponse:
        """Upload user profile picture to storage."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(user_id)
        if not user:
            raise UserNotFoundError(f"User with ID {user_id} not found")

        try:
            # Upload to storage using user ID
            photo_url = await storage_service.upload_profile_picture(user_id, file)

            # Update user record with new photo URL
            await self.user_repository.update_user(UUID(user_id), {"photo_url": photo_url})
            
            return ProfilePictureUploadResponse(
                photo_url=photo_url,
                message="Profile picture uploaded successfully"
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to upload profile picture: {str(e)}")

    # Organization Membership Methods

    async def get_user_organizations(
        self, 
        user_id: str,
        limit: int = 50,
        offset: int = 0
    ) -> UserOrganizationsResponse:
        """Get organizations that a user belongs to."""
        # Get user's memberships
        memberships = await self.organization_member_repository.get_user_organizations(user_id)
        
        # Convert to response format
        organization_memberships = []
        for membership in memberships:
            org_info = None
            if membership.organization:
                org_info = OrganizationInfo(
                    id=str(membership.organization.id),
                    name=membership.organization.name,
                    logoUrl=membership.organization.logo_url
                )
            
            organization_memberships.append(
                UserOrganizationMembershipResponse(
                    organizationId=str(membership.organization_id),
                    role=membership.role,
                    joinedAt=membership.joined_at,
                    organization=org_info
                )
            )
        
        return UserOrganizationsResponse(
            organizations=organization_memberships,
            total=len(organization_memberships)
        )

    async def get_user_role_in_organization(
        self,
        user_id: str,
        organization_id: str
    ) -> UserRoleResponse:
        """Get user's role in a specific organization."""
        role = await self.organization_member_repository.get_user_role_in_organization(
            user_id, organization_id
        )
        
        return UserRoleResponse(
            role=role,
            isMember=role is not None
        )

    async def is_user_organization_member(
        self,
        user_id: str,
        organization_id: str
    ) -> MembershipStatusResponse:
        """Check if user is a member of an organization."""
        is_member = await self.organization_member_repository.is_user_organization_member(
            user_id, organization_id
        )
        
        return MembershipStatusResponse(
            isMember=is_member,
            organizationId=organization_id,
            userId=user_id
        )

    async def add_user_to_organization(
        self,
        user_id: str,
        organization_id: str,
        role: str = "member"
    ) -> UserOrganizationMembershipResponse:
        """Add user to organization with specified role."""
        membership = await self.organization_member_repository.add_user_to_organization(
            user_id, organization_id, role
        )
        
        # Get organization info for response
        organization = await self.organization_repository.get_by_id(organization_id)
        if not organization:
            organization = await self.organization_repository.get_by_legacy_firestore_id(organization_id)
        org_info = None
        if organization:
            org_info = OrganizationInfo(
                id=str(organization.id),
                name=organization.name,
                logoUrl=organization.logo_url
            )
        
        return UserOrganizationMembershipResponse(
            organizationId=str(membership.organization_id),
            role=membership.role,
            joinedAt=membership.joined_at,
            organization=org_info
        )

    async def remove_user_from_organization(
        self,
        user_id: str,
        organization_id: str
    ) -> bool:
        """Remove user from organization."""
        return await self.organization_member_repository.remove_user_from_organization(
            user_id, organization_id
        )

    async def update_user_organization_role(
        self,
        user_id: str,
        organization_id: str,
        role: str
    ) -> Optional[UserOrganizationMembershipResponse]:
        """Update user's role in organization."""
        membership = await self.organization_member_repository.update_user_organization_role(
            user_id, organization_id, role
        )
        
        if not membership:
            return None
        
        # Get organization info for response
        organization = await self.organization_repository.get_by_id(organization_id)
        if not organization:
            organization = await self.organization_repository.get_by_legacy_firestore_id(organization_id)
        org_info = None
        if organization:
            org_info = OrganizationInfo(
                id=str(organization.id),
                name=organization.name,
                logoUrl=organization.logo_url
            )
        
        return UserOrganizationMembershipResponse(
            organizationId=str(membership.organization_id),
            role=membership.role,
            joinedAt=membership.joined_at,
            organization=org_info
        )

    async def get_users_in_organization(
        self,
        organization_id: str,
        user_ids: List[str]
    ) -> List[UserOrganizationMembershipResponse]:
        """Get specific users in an organization by their IDs."""
        memberships = await self.organization_member_repository.get_users_in_organization_by_ids(
            organization_id, user_ids
        )
        
        # Convert to response format
        user_memberships = []
        for membership in memberships:
            org_info = None
            if membership.organization:
                org_info = OrganizationInfo(
                    id=str(membership.organization.id),
                    name=membership.organization.name,
                    logoUrl=membership.organization.logo_url
                )
            
            user_memberships.append(
                UserOrganizationMembershipResponse(
                    organizationId=str(membership.organization_id),
                    role=membership.role,
                    joinedAt=membership.joined_at,
                    organization=org_info
                )
            )
        
        return user_memberships
