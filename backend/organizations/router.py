"""
Merged Organization management API router with JWT authentication.
Combines functionality from auth/organization_router.py and organizations/router.py
"""

from typing import Any, Dict, List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from services.cloudflare_custom_hostname_service import CloudflareCustomHostnameError
from .custom_domain_service import CustomDomainService
from .services import OrganizationService
from .schemas import (
    OrganizationCreate, OrganizationUpdate, OrganizationResponse,
    OrganizationMemberResponse, OrganizationInvitationCreate, OrganizationInvitationResponse,
    OrganizationInvitationAccept, OrganizationInvitationAcceptByToken, InvitationValidationResponse,
    OrganizationListResponse, OrganizationMemberListResponse, OrganizationInvitationListResponse,
    OrganizationDeleteResponse, OrganizationLogoUploadResponse, OrganizationCompanyUpdate,
    OrganizationCompanyContextGenerate, AddMemberRequest, UpdateMemberRoleRequest,
    CustomDomainCreateRequest, CustomDomainStateResponse, CustomDomainDeleteResponse,
    PronunciationLibraryResponse, PronunciationLibraryUpdateRequest,
)
from .pronunciation_service import OrganizationPronunciationLibraryService

router = APIRouter(prefix="/api/organizations", tags=["Organizations"])


# Organization CRUD Operations

@router.post("/", response_model=OrganizationResponse, status_code=status.HTTP_201_CREATED)
async def create_organization(
    request: OrganizationCreate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Create a new organization."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.create_organization(request, str(current_user.id))
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create organization")


@router.get("/", response_model=OrganizationListResponse)
async def list_user_organizations(
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """List organizations for current user."""
    org_service = OrganizationService(session)
    
    try:
        organizations = await org_service.list_user_organizations(str(current_user.id))
        return organizations
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch organizations")


@router.get("/{org_id}", response_model=OrganizationResponse)
async def get_organization(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get organization by ID."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.get_organization(org_id, str(current_user.id))
        if not organization:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch organization")


@router.get("/{org_id}/pronunciation-library", response_model=PronunciationLibraryResponse)
async def get_pronunciation_library(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = OrganizationPronunciationLibraryService(session)
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid organization ID format")

    try:
        response = await service.get_library(
            organization_id=org_uuid,
            user_id=current_user.id,
        )
        return response
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load pronunciation library",
        )


@router.put("/{org_id}/pronunciation-library", response_model=PronunciationLibraryResponse)
async def update_pronunciation_library(
    org_id: str,
    request: PronunciationLibraryUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    service = OrganizationPronunciationLibraryService(session)
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid organization ID format")

    try:
        response = await service.update_library(
            organization_id=org_uuid,
            user_id=current_user.id,
            request=request,
        )
        return response
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc) or "Failed to sync pronunciation library with Cartesia",
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update pronunciation library",
        )


@router.put("/{org_id}", response_model=OrganizationResponse)
async def update_organization(
    org_id: str,
    request: OrganizationUpdate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Update organization (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        updated_org = await org_service.update_organization(org_id, request, str(current_user.id))
        if not updated_org:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")
        return updated_org
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update organization")


@router.delete("/{org_id}", response_model=OrganizationDeleteResponse)
async def delete_organization(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Delete organization (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        result = await org_service.delete_organization(org_id, str(current_user.id))
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to delete organization")


@router.get("/{org_id}/custom-domain", response_model=CustomDomainStateResponse)
async def get_custom_domain(
    org_id: str,
    force_refresh: bool = Query(False, alias="force_refresh"),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Fetch the organization's custom domain and current setup target."""
    service = CustomDomainService(session)

    try:
        organization_id = UUID(org_id)
        result = await service.get_custom_domain(
            organization_id=organization_id,
            user_id=current_user.id,
            force_refresh=force_refresh,
        )
        return result
    except ValueError as e:
        message = str(e)
        status_code = status.HTTP_403_FORBIDDEN if "access" in message.lower() else status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=status_code, detail=message)
    except CloudflareCustomHostnameError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch custom domain")


@router.post("/{org_id}/custom-domain", response_model=CustomDomainStateResponse, status_code=status.HTTP_201_CREATED)
async def create_custom_domain(
    org_id: str,
    request: CustomDomainCreateRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Register a custom domain for the organization."""
    service = CustomDomainService(session)

    try:
        organization_id = UUID(org_id)
        result = await service.create_custom_domain(
            organization_id=organization_id,
            user_id=current_user.id,
            domain=request.domain,
        )
        return result
    except ValueError as e:
        message = str(e)
        lower = message.lower()
        if "admin access" in lower or "access" in lower:
            status_code = status.HTTP_403_FORBIDDEN
        elif "already" in lower or "delete it before adding a new one" in lower:
            status_code = status.HTTP_409_CONFLICT
        else:
            status_code = status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=status_code, detail=message)
    except CloudflareCustomHostnameError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create custom domain")


@router.delete("/{org_id}/custom-domain", response_model=CustomDomainDeleteResponse)
async def delete_custom_domain(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Delete the organization's custom domain mapping."""
    service = CustomDomainService(session)

    try:
        organization_id = UUID(org_id)
        result = await service.delete_custom_domain(
            organization_id=organization_id,
            user_id=current_user.id,
        )
        return result
    except ValueError as e:
        message = str(e)
        status_code = status.HTTP_403_FORBIDDEN if "access" in message.lower() else status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=status_code, detail=message)
    except CloudflareCustomHostnameError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to delete custom domain")


# Organization Members Management

@router.get("/{org_id}/members", response_model=OrganizationMemberListResponse)
async def get_organization_members(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get organization members."""
    org_service = OrganizationService(session)
    
    try:
        members = await org_service.get_organization_members(org_id, str(current_user.id))
        return members
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch organization members")


@router.post("/{org_id}/members", response_model=OrganizationMemberResponse, status_code=status.HTTP_201_CREATED)
async def add_organization_member(
    org_id: str,
    request: AddMemberRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Add member to organization (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        member = await org_service.add_member(org_id, request, str(current_user.id))
        return member
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to add organization member")


@router.put("/{org_id}/members/{member_user_id}/role", response_model=OrganizationMemberResponse)
async def update_member_role(
    org_id: str,
    member_user_id: str,
    request: UpdateMemberRoleRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Update organization member role (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        member = await org_service.update_member_role(org_id, member_user_id, request, str(current_user.id))
        return member
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update organization member")


@router.delete("/{org_id}/members/{member_user_id}", response_model=OrganizationDeleteResponse)
async def remove_organization_member(
    org_id: str,
    member_user_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Remove member from organization (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        result = await org_service.remove_member(org_id, member_user_id, str(current_user.id))
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to remove organization member")


# Organization Invitations

@router.post("/{org_id}/invitations", response_model=OrganizationInvitationResponse, status_code=status.HTTP_201_CREATED)
async def create_organization_invitation(
    org_id: str,
    request: OrganizationInvitationCreate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Create organization invitation (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        invitation = await org_service.create_invitation(org_id, request, str(current_user.id))
        return invitation
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error creating organization invitation: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to create organization invitation: {str(e)}")


@router.get("/{org_id}/invitations", response_model=OrganizationInvitationListResponse)
async def list_organization_invitations(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """List organization invitations (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        invitations = await org_service.list_organization_invitations(org_id, str(current_user.id))
        return invitations
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch organization invitations")


@router.post("/{org_id}/invitations/accept", response_model=OrganizationResponse)
async def accept_organization_invitation(
    org_id: str,
    request: OrganizationInvitationAccept,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Accept organization invitation."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.accept_invitation(org_id, request, str(current_user.id))
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to accept organization invitation")


@router.post("/invitations/accept-by-token", response_model=OrganizationResponse)
async def accept_invitation_by_token(
    request: OrganizationInvitationAcceptByToken,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Accept organization invitation by token."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.accept_invitation_by_token(request, str(current_user.id))
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to accept organization invitation")


@router.delete("/{org_id}/invitations")
async def revoke_organization_invitation(
    org_id: str,
    email: str = Query(..., description="Email of the invitation to revoke"),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Revoke organization invitation (admin only)."""
    org_service = OrganizationService(session)
    
    try:
        await org_service.revoke_invitation(org_id, email, str(current_user.id))
        return {"message": "Invitation revoked successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to revoke organization invitation")


# Public invitation endpoints (no auth required)

@router.get("/invitations/validate", response_model=InvitationValidationResponse)
async def validate_invitation_token(
    token: str = Query(..., description="Invitation token to validate", min_length=1, max_length=500),
    session: AsyncSession = Depends(get_session)
):
    """Validate invitation token (public endpoint with security measures)."""
    from auth.session_dependency import get_session
    import re
    
    # Input validation - ensure token contains only allowed characters
    if not re.match(r'^[a-zA-Z0-9\-_\.]+$', token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, 
            detail="Invalid token format"
        )
    
    try:
        org_service = OrganizationService(session)
        validation_result = await org_service.validate_invitation(token)
        return validation_result
    except ValueError as e:
        # Don't expose internal errors - return generic message
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, 
            detail="Invalid invitation token"
        )
    except Exception as e:
        # Log the error internally but don't expose details
        print(f"[SECURITY] Invitation validation error: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail="Unable to validate invitation"
        )


@router.get("/invitations/by-email")
async def get_pending_invitation_by_email(
    email: str = Query(..., description="Email to check for pending invitations"),
    session: AsyncSession = Depends(get_session)
):
    """Get pending invitation by email (public endpoint)."""
    org_service = OrganizationService(session)
    
    try:
        # This would need to be implemented in the service
        return {"message": "Feature not yet implemented"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to fetch invitation")


@router.post("/invitations/accept-supabase", response_model=OrganizationResponse)
async def accept_invitation_supabase(
    email: str = Query(..., description="User email"),
    org_id: str = Query(..., description="Organization ID"),
    role: str = Query(..., description="Role in organization"),
    access_token: str = Query(..., description="Supabase access token"),
    session: AsyncSession = Depends(get_session)
):
    """Accept organization invitation via Supabase authentication."""
    org_service = OrganizationService(session)
    
    try:
        # Verify the Supabase access token and get user
        from auth.supabase_auth import SupabaseAuthService
        supabase_auth = SupabaseAuthService()
        
        # Verify the access token and validate the email provided as a parameter (to prevent security bypassing)
        user_info = await supabase_auth.verify_token(access_token)
        if not user_info or user_info.get("email") != email:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
        
        # Accept the invitation
        organization = await org_service.accept_invitation_supabase(
            email=email,
            org_id=org_id,
            role=role,
            user_info=user_info
        )
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to accept invitation: {str(e)}")


# File Upload and Company Management (unique to new router)

@router.post("/{org_id}/upload-logo", response_model=OrganizationLogoUploadResponse)
async def upload_organization_logo(
    org_id: str,
    file: UploadFile = File(...),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Upload organization logo."""
    # Validate file type
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File must be an image")
    
    # Validate file size (5MB limit)
    max_size = 5 * 1024 * 1024  # 5MB
    if file.size and file.size > max_size:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File too large. Maximum size is 5MB")
    
    org_service = OrganizationService(session)
    
    try:
        result = await org_service.upload_logo(org_id, file, str(current_user.id))
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.put("/{org_id}/company", response_model=OrganizationResponse)
async def update_organization_company_data(
    org_id: str,
    request: OrganizationCompanyUpdate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Update organization company data."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.update_company_data(org_id, request, str(current_user.id))
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/{org_id}/company/generate-context", response_model=OrganizationResponse)
async def generate_organization_company_context(
    org_id: str,
    request: OrganizationCompanyContextGenerate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Generate organization company context from URL."""
    org_service = OrganizationService(session)
    
    try:
        organization = await org_service.generate_company_context(org_id, request, str(current_user.id))
        return organization
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
