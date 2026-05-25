"""
User-related Pydantic schemas for API operations - Firestore compatible.
"""

from datetime import datetime
from typing import Dict, Optional, Any, List
from pydantic import BaseModel, Field, ConfigDict
from uuid import UUID


class UserOrganizationMembership(BaseModel):
    """User organization membership data."""
    role: str = Field(..., description="User role in organization")
    joinedAt: datetime = Field(..., description="When user joined organization")
    status: str = Field(default="active", description="Membership status")
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class UserBase(BaseModel):
    """Base user schema with common fields."""
    email: Optional[str] = Field(None, description="User email address")
    display_name: Optional[str] = Field(None, alias="displayName", description="User display name")
    photo_url: Optional[str] = Field(None, alias="photoURL", description="User profile photo URL")
    timezone: Optional[str] = Field(None, description="User timezone (e.g., 'America/New_York')")
    current_organization_id: Optional[str] = Field(None, alias="currentOrganizationId", description="Current active organization ID")
    
    model_config = ConfigDict(
        populate_by_name=True,
        alias_generator=None
    )


class UserCreate(UserBase):
    """Schema for creating a new user."""
    uid: str = Field(..., description="Supabase user ID")
    email: str = Field(..., description="User email address (required for creation)")


class UserUpdate(UserBase):
    """Schema for updating user data."""
    pass  # All fields are optional in UserBase


class UserResponse(UserBase):
    """Schema for user API responses."""
    id: str = Field(..., description="Internal user ID")
    uid: Optional[str] = Field(..., description="Supabase user ID")
    email: str = Field(..., description="User email address")
    created_at: datetime = Field(..., alias="createdAt", description="User creation timestamp")
    updated_at: Optional[datetime] = Field(None, alias="updatedAt", description="Last update timestamp")
    organizations: Optional[Dict[str, UserOrganizationMembership]] = Field(
        None, 
        description="Organization memberships mapped by organization ID"
    )
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class UserCreateOrUpdateRequest(BaseModel):
    """Schema for create or update user operation."""
    uid: str = Field(..., description="Supabase user ID")
    email: Optional[str] = Field(None, description="User email address")
    display_name: Optional[str] = Field(None, alias="displayName", description="User display name")
    photo_url: Optional[str] = Field(None, alias="photoURL", description="User profile photo URL")
    
    model_config = ConfigDict(populate_by_name=True)


class UserCreateOrUpdateResponse(BaseModel):
    """Schema for create or update user response."""
    user_data: UserResponse = Field(..., alias="userData", description="User data")
    is_new_user: bool = Field(..., alias="isNewUser", description="Whether this is a new user")
    
    model_config = ConfigDict(populate_by_name=True)


class UserKnowledgeSourcesResponse(BaseModel):
    """Schema for user knowledge sources response."""
    knowledge_sources: list = Field(..., alias="knowledgeSources", description="List of user's knowledge sources")
    
    model_config = ConfigDict(populate_by_name=True)


class UserDocumentUpdateRequest(BaseModel):
    """Schema for updating specific user document fields."""
    display_name: Optional[str] = Field(None, alias="displayName", description="User display name")
    photo_url: Optional[str] = Field(None, alias="photoURL", description="User profile photo URL")
    timezone: Optional[str] = Field(None, description="User timezone")
    current_organization_id: Optional[str] = Field(None, alias="currentOrganizationId", description="Current organization ID")
    organizations: Optional[Dict[str, UserOrganizationMembership]] = Field(
        None, 
        description="Organization memberships"
    )
    
    model_config = ConfigDict(populate_by_name=True)


class UserDeleteResponse(BaseModel):
    """Schema for user deletion response."""
    message: str = Field(..., description="Deletion confirmation message")
    deleted_uid: str = Field(..., alias="deletedUid", description="ID of deleted user")
    
    model_config = ConfigDict(populate_by_name=True)


class PasswordChangeRequest(BaseModel):
    """Schema for password change request."""
    current_password: str = Field(..., alias="currentPassword", description="Current password")
    new_password: str = Field(..., alias="newPassword", description="New password")
    
    model_config = ConfigDict(populate_by_name=True)


class PasswordChangeResponse(BaseModel):
    """Schema for password change response."""
    message: str = Field(..., description="Success message")
    
    model_config = ConfigDict(populate_by_name=True)


class ProfilePictureUploadResponse(BaseModel):
    """Schema for profile picture upload response."""
    photo_url: str = Field(..., alias="photoUrl", description="New profile picture URL")
    message: str = Field(..., description="Success message")
    
    model_config = ConfigDict(populate_by_name=True)


# Organization membership schemas for user context
class OrganizationInfo(BaseModel):
    """Basic organization information."""
    id: str = Field(..., description="Organization ID")
    name: str = Field(..., description="Organization name")
    logo_url: Optional[str] = Field(None, alias="logoUrl", description="Organization logo URL")
    
    model_config = ConfigDict(populate_by_name=True)


class UserOrganizationMembershipResponse(BaseModel):
    """Schema for user's organization membership response."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    role: str = Field(..., description="User's role in organization")
    joined_at: datetime = Field(..., alias="joinedAt", description="When user joined organization")
    organization: Optional[OrganizationInfo] = Field(None, description="Organization information")
    
    model_config = ConfigDict(
        populate_by_name=True,
        json_encoders={datetime: lambda v: v.isoformat()}
    )


class UserOrganizationsResponse(BaseModel):
    """Schema for user's organizations list."""
    organizations: List[UserOrganizationMembershipResponse] = Field(
        ..., description="List of user's organization memberships"
    )
    total: int = Field(..., description="Total count of organizations")
    
    model_config = ConfigDict(populate_by_name=True)


class UserRoleResponse(BaseModel):
    """Schema for user role in organization response."""
    role: Optional[str] = Field(None, description="User's role in organization (null if not a member)")
    is_member: bool = Field(..., alias="isMember", description="Whether user is a member of the organization")
    
    model_config = ConfigDict(populate_by_name=True)


class MembershipStatusResponse(BaseModel):
    """Schema for membership status response."""
    is_member: bool = Field(..., alias="isMember", description="Whether user is a member")
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    user_id: str = Field(..., alias="userId", description="User ID")
    
    model_config = ConfigDict(populate_by_name=True)
