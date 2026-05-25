"""
Pydantic schemas for authentication and user management.
"""

from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, EmailStr, Field, AliasChoices
from uuid import UUID

# User schemas
class UserBase(BaseModel):
    email: EmailStr
    display_name: Optional[str] = None
    photo_url: Optional[str] = None
    timezone: Optional[str] = "America/New_York"

class UserCreate(UserBase):
    invitation_token: Optional[str] = None


class UserSignIn(BaseModel):
    email: EmailStr
    password: str

class UserGoogleSignIn(BaseModel):
    google_token: str = Field(validation_alias=AliasChoices("google_token", "id_token"))
    invitation_token: Optional[str] = None
    context: str = Field(default="login", pattern="^(login|signup)$")

class GoogleOAuthUrlRequest(BaseModel):
    redirect_url: str
    invitation_token: Optional[str] = None
    context: str = Field(default="login", pattern="^(login|signup)$")

class GoogleOAuthCallbackRequest(BaseModel):
    code: str
    state: Optional[str] = None
    context: str = Field(default="login", pattern="^(login|signup)$")
    redirect_uri: str

class UserResponse(UserBase):
    id: UUID
    current_organization_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    organizations: List[Dict[str, Any]] = []

    class Config:
        from_attributes = True

class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    photo_url: Optional[str] = None
    timezone: Optional[str] = None
    current_organization_id: Optional[UUID] = None

class PasswordReset(BaseModel):
    email: EmailStr

class PasswordResetConfirm(BaseModel):
    token: str
    new_password: str = Field(..., min_length=8)

# Organization schemas
class OrganizationBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)

class OrganizationCreate(OrganizationBase):
    company_url: Optional[str] = None

class OrganizationResponse(OrganizationBase):
    id: UUID
    legacy_firestore_id: Optional[str]
    created_by_user_id: UUID
    created_at: datetime
    updated_at: datetime
    member_count: Optional[int] = 0

    class Config:
        from_attributes = True

class OrganizationUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)

# Organization Member schemas
class OrganizationMemberBase(BaseModel):
    role: str = Field(..., pattern="^(admin|member|viewer)$")

class OrganizationMemberCreate(OrganizationMemberBase):
    user_id: UUID

class OrganizationMemberResponse(OrganizationMemberBase):
    id: UUID
    organization_id: UUID
    user_id: UUID
    joined_at: datetime
    created_at: datetime
    # User details
    user_email: Optional[str] = None
    user_display_name: Optional[str] = None
    user_photo_url: Optional[str] = None

    class Config:
        from_attributes = True

class OrganizationMemberUpdate(BaseModel):
    role: Optional[str] = Field(None, pattern="^(admin|member|viewer)$")

# Organization Invitation schemas
class OrganizationInvitationBase(BaseModel):
    email: EmailStr
    role: str = Field(..., pattern="^(admin|member|viewer)$")

class OrganizationInvitationCreate(OrganizationInvitationBase):
    pass

class OrganizationInvitationResponse(OrganizationInvitationBase):
    id: UUID
    organization_id: UUID
    status: str
    invited_by: Optional[UUID]
    token: Optional[str] = None
    invited_at: datetime
    expires_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    created_at: datetime
    # Organization details
    organization_name: Optional[str] = None
    # Inviter details
    invited_by_display_name: Optional[str] = None
    invited_by_email: Optional[str] = None

    class Config:
        from_attributes = True

class InvitationAccept(BaseModel):
    token: str
    user_email: EmailStr

class InvitationValidation(BaseModel):
    valid: bool
    invitation: Optional[OrganizationInvitationResponse] = None

# Extension Auth schemas
class ExtensionAuthTokenCreate(BaseModel):
    organization_id: UUID

class ExtensionAuthTokenResponse(BaseModel):
    token_id: UUID
    expires_at: datetime

class ExtensionAuthTokenConsume(BaseModel):
    token_id: UUID

class ExtensionAuthTokenConsumeResponse(BaseModel):
    user_id: UUID
    organization_id: UUID

# Authentication response schemas
class AuthResponse(BaseModel):
    user: UserResponse
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 3600  # 1 hour in seconds
    session_id: Optional[str] = None
    session_expires_at: Optional[datetime] = None

class RefreshTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 3600

class SupabasePasswordUpdate(BaseModel):
    access_token: str
    new_password: str
    refresh_token: Optional[str] = None

# Error schemas
class ErrorResponse(BaseModel):
    detail: str
    error_code: Optional[str] = None

class ValidationErrorResponse(BaseModel):
    detail: str
    errors: List[Dict[str, Any]]
