"""
Organization-related Pydantic schemas for API operations.
"""

from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Literal
from pydantic import BaseModel, Field, ConfigDict, validator, field_validator, model_validator
from uuid import UUID

class CompanyKeyFeatureResponse(BaseModel):
    """Schema for company key feature response."""
    id: str = Field(..., description="Key feature ID")
    feature_text: str = Field(..., description="Feature description text")
    display_order: int = Field(..., description="Display order")
    
    model_config = ConfigDict(populate_by_name=True)


class CompanyProfileResponse(BaseModel):
    """Schema for company profile response."""
    id: str = Field(..., description="Company profile ID")
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    company_name: str = Field(..., alias="companyName", description="Company name")
    product: Optional[str] = Field(None, description="Product description")
    summary: Optional[str] = Field(None, description="Company summary")
    tone_guide: Optional[str] = Field(None, alias="toneGuide", description="Tone guide")
    help_center_url: Optional[str] = Field(None, alias="helpCenterUrl", description="Help center URL")
    key_features: Optional[List[CompanyKeyFeatureResponse]] = Field(None, alias="keyFeatures", description="Company key features")
    created_at: datetime = Field(..., alias="createdAt", description="Creation timestamp")
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class OrganizationBase(BaseModel):
    """Base organization schema with common fields."""
    name: str = Field(..., description="Organization name")
    logo_url: Optional[str] = Field(None, alias="logoUrl", description="Organization logo URL")
    support_email: Optional[str] = Field(None, alias="supportEmail", description="Support email for ticket escalation")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationCreate(OrganizationBase):
    """Schema for creating a new organization."""
    name: str = Field(..., alias="name", description="Name of the organization being created")
    company_url: Optional[str] = Field(None, alias="companyUrl", description="Company URL for context generation")
    
class OrganizationHyperspellCredential(BaseModel):
    user_token: str = Field(..., description="Hyperspell User Token")
    token_expires_at: Optional[datetime] = Field(None, description="Hyperspell Token Expiration Date and Time")


class OrganizationUpdate(BaseModel):
    """Schema for updating organization data."""
    name: Optional[str] = Field(None, description="Organization name")
    logo_url: Optional[str] = Field(None, alias="logoUrl", description="Organization logo URL") 
    support_email: Optional[str] = Field(None, alias="supportEmail", description="Support email")
    platform_resources: Optional[Dict[str, Any]] = Field(None, alias="platformResources", description="Platform resources")
    company: Optional[Dict[str, Any]] = Field(None, description="Company data")
    hyperspell: Optional[OrganizationHyperspellCredential] = Field(None, description="Hyperspell credentials")
    removeHyperspell: Optional[bool] = Field(None, description="Indicates if the hyperspell link should be removed")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationResponse(OrganizationBase):
    """Schema for organization API responses."""
    id: str = Field(..., description="Organization ID")
    created_by: Optional[str] = Field(None, alias="createdBy", description="User ID who created the organization")
    created_at: datetime = Field(..., alias="createdAt", description="Creation timestamp")
    member_ids: Optional[List[str]] = Field(default_factory=list, alias="memberIds", description="List of member user IDs")
    platform_resources: Optional[Dict[str, Any]] = Field(None, alias="platformResources", description="Platform resources")
    company: Optional[CompanyProfileResponse] = Field(None, description="Company data")
    company_url: Optional[str] = Field(None, alias="companyUrl", description="Company Website URL")
    logo_url: Optional[str] = Field(None, alias="logoUrl", description="Company Logo URL")
    support_email: Optional[str] = Field(None, alias="supportEmail", description="Company Support Email")
    hyperspell_api_key: Optional[str] = Field(None, alias="hyperspellApiKey", description="Hyperspell API key (encrypted)")
    hyperspell: Optional[OrganizationHyperspellCredential] = Field(None, description="Hyperspell credentials")
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class OrganizationMemberBase(BaseModel):
    """Base organization member schema."""
    user_id: str = Field(..., alias="userId", description="User ID")
    role: Literal["admin", "owner", "member"] = Field(..., description="Member role")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationMemberResponse(OrganizationMemberBase):
    """Schema for organization member responses."""
    id: str = Field(..., description="Member ID")
    organization_id: str = Field(..., alias="organization_id", description="Organization ID")
    joined_at: datetime = Field(..., alias="joinedAt", description="When user joined")
    display_name: Optional[str] = Field(None, alias="displayName", description="User display name")
    email: Optional[str] = Field(None, description="User email")
    photo_url: Optional[str] = Field(None, alias="photoURL", description="User photo URL")
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class OrganizationInvitationBase(BaseModel):
    """Base organization invitation schema."""
    email: str = Field(..., description="Invited email address")
    role: Literal["admin", "owner", "member"] = Field(..., description="Invited role")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationInvitationCreate(OrganizationInvitationBase):
    """Schema for creating organization invitation."""
    pass


class OrganizationInvitationResponse(OrganizationInvitationBase):
    """Schema for organization invitation responses."""
    id: str = Field(..., description="Invitation ID (email)")
    organization_id: str = Field(..., alias="organization_id", description="Organization ID") 
    invited_by: str = Field(..., alias="invitedBy", description="User ID who sent invitation")
    status: Literal["pending", "accepted", "expired"] = Field(..., description="Invitation status")
    token: str = Field(..., description="Invitation token")
    invited_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), alias="createdAt", description="Creation timestamp")
    expires_at: Optional[datetime] = Field(None, alias="expiresAt", description="Expiration timestamp")
    
    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True
    )


class OrganizationInvitationAccept(BaseModel):
    """Schema for accepting organization invitation."""
    invitation_id: str = Field(..., alias="invitationId", description="Invitation ID")


class OrganizationInvitationAcceptByToken(BaseModel):
    """Schema for accepting invitation by token."""
    token: str = Field(..., description="Invitation token")
    user_email: str = Field(..., alias="userEmail", description="User email")


class InvitationValidationResponse(BaseModel):
    """Schema for invitation validation response."""
    valid: bool = Field(..., description="Whether invitation is valid")
    invitation: Optional[OrganizationInvitationResponse] = Field(None, description="Invitation details if valid")
    user_exists: bool = Field(default=False, description="Whether the invited user already has an account")

    model_config = ConfigDict(populate_by_name=True)


class OrganizationListResponse(BaseModel):
    """Schema for organization list response."""
    organizations: List[OrganizationResponse] = Field(..., description="List of organizations")
    total: Optional[int] = Field(None, description="Total count")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationMemberListResponse(BaseModel):
    """Schema for organization member list response."""
    members: List[OrganizationMemberResponse] = Field(..., description="List of organization members")
    total: Optional[int] = Field(None, description="Total count")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationInvitationListResponse(BaseModel):
    """Schema for organization invitation list response."""
    invitations: List[OrganizationInvitationResponse] = Field(..., description="List of pending invitations")
    total: Optional[int] = Field(None, description="Total count")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationDeleteResponse(BaseModel):
    """Schema for organization deletion response."""
    message: str = Field(..., description="Deletion confirmation message")
    deleted_id: str = Field(..., alias="deletedId", description="ID of deleted organization")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationLogoUploadResponse(BaseModel):
    """Schema for organization logo upload response."""
    logo_url: str = Field(..., alias="logoUrl", description="New logo URL")
    message: str = Field(..., description="Success message")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationCompanyUpdate(BaseModel):
    """Schema for updating organization company data."""
    company_data: Dict[str, Any] = Field(..., alias="companyData", description="Company data to update")
    
    model_config = ConfigDict(populate_by_name=True)


class OrganizationCompanyContextGenerate(BaseModel):
    """Schema for generating organization company context."""
    url: str = Field(..., alias="companyUrl", description="Company URL to generate context from")
    
    model_config = ConfigDict(populate_by_name=True)


class AddMemberRequest(BaseModel):
    """Schema for adding organization member."""
    user_id: str = Field(..., alias="userId", description="User ID to add")
    role: Literal["admin", "owner", "member"] = Field(..., description="Member role")
    
    model_config = ConfigDict(populate_by_name=True)


class UpdateMemberRoleRequest(BaseModel):
    """Schema for updating member role."""
    role: Literal["admin", "owner", "member"] = Field(..., description="New role")
    
    model_config = ConfigDict(populate_by_name=True)


class CustomDomainCreateRequest(BaseModel):
    """Schema for registering an organization custom domain."""

    domain: str = Field(..., min_length=1, description="Customer-owned hostname, e.g. demo.acme.com")


class CustomDomainResponse(BaseModel):
    """Organization custom-domain details returned to the platform."""

    domain: str
    status: Literal["pending", "active", "failed"]
    cloudflare_status: Optional[str] = None
    failure_reason: Optional[str] = None
    last_checked_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CustomDomainStateResponse(BaseModel):
    """State wrapper for organization custom-domain settings."""

    custom_domain: Optional[CustomDomainResponse] = None
    dns_target: str


class CustomDomainDeleteResponse(BaseModel):
    """Response for deleting an organization custom domain."""

    success: bool


# API Key schemas
class ApiKeyCreateRequest(BaseModel):
    label: Optional[str] = Field(None, description="Label to identify the key")
    rate_limit_per_min: Optional[int] = Field(None, alias="rateLimitPerMin", description="Optional per-minute rate limit")


class ApiKeyCreateResponse(BaseModel):
    id: str = Field(..., description="API key ID")
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    label: Optional[str] = Field(None, description="Key label")
    scopes: List[str] = Field(default_factory=list, description="Granted scopes")
    active: bool = Field(default=True, description="Whether the key is active")
    rate_limit_per_min: Optional[int] = Field(None, alias="rateLimitPerMin", description="Per-minute rate limit")
    created_at: datetime = Field(..., alias="createdAt", description="Creation time")
    token: str = Field(..., description="Plaintext API key (only returned once)")

    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat()},
        populate_by_name=True,
    )


class ApiKeyListItem(BaseModel):
    id: str
    organization_id: str = Field(..., alias="organizationId")
    label: Optional[str] = None
    scopes: List[str] = Field(default_factory=list)
    active: bool = True
    rate_limit_per_min: Optional[int] = Field(None, alias="rateLimitPerMin")
    created_at: datetime = Field(..., alias="createdAt")
    last_used_at: Optional[datetime] = Field(None, alias="lastUsedAt")

    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat() if v else None},
        populate_by_name=True,
    )


class ApiKeyListResponse(BaseModel):
    keys: List[ApiKeyListItem]


MAX_PRONUNCIATION_LIBRARY_ENTRIES = 250


class PronunciationLibraryEntry(BaseModel):
    text: str = Field(..., description="Word or phrase to match")
    alias: str = Field(..., description="Pronunciation alias (IPA or sounds-like)")

    @field_validator("text", "alias")
    @classmethod
    def validate_non_empty_value(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Value cannot be empty")
        return cleaned


class PronunciationLibraryUpdateRequest(BaseModel):
    entries: List[PronunciationLibraryEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_entries(self) -> "PronunciationLibraryUpdateRequest":
        if len(self.entries) > MAX_PRONUNCIATION_LIBRARY_ENTRIES:
            raise ValueError(
                f"Pronunciation library can contain at most {MAX_PRONUNCIATION_LIBRARY_ENTRIES} entries"
            )

        seen_text: set[str] = set()
        for entry in self.entries:
            normalized_text = entry.text.strip().lower()
            if normalized_text in seen_text:
                raise ValueError("Each word/phrase must be unique (case-insensitive)")
            seen_text.add(normalized_text)

        return self


class PronunciationLibraryResponse(BaseModel):
    organization_id: str = Field(..., alias="organizationId")
    cartesia_dict_id: Optional[str] = Field(None, alias="cartesiaDictId")
    entries: List[PronunciationLibraryEntry] = Field(default_factory=list)
    updated_at: Optional[datetime] = Field(None, alias="updatedAt")

    model_config = ConfigDict(
        json_encoders={datetime: lambda v: v.isoformat() if v else None},
        populate_by_name=True,
    )
