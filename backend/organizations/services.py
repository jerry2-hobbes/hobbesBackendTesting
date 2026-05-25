"""
Organization service with CRUD operations - Firestore compatible.
"""

import secrets
import sys
import os
import base64
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import UploadFile, HTTPException
from auth.supabase_auth import SupabaseAuthService
from db.models.user import User
from db.models.organization import Organization
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository
from db.repositories.organization_invitation_repository import OrganizationInvitationRepository
from db.repositories.hyperspell_credential_repository import HyperspellCredentialRepository
from db.repositories.company_profile_repository import CompanyProfileRepository
from auth.repositories import UserRepository
from .schemas import (
    OrganizationCreate, OrganizationHyperspellCredential, OrganizationUpdate, OrganizationResponse,
    OrganizationMemberResponse, OrganizationInvitationCreate, OrganizationInvitationResponse,
    OrganizationInvitationAccept, OrganizationInvitationAcceptByToken, InvitationValidationResponse,
    OrganizationListResponse, OrganizationMemberListResponse, OrganizationInvitationListResponse,
    OrganizationDeleteResponse, OrganizationLogoUploadResponse, OrganizationCompanyUpdate,
    OrganizationCompanyContextGenerate, AddMemberRequest, UpdateMemberRoleRequest,
    CompanyProfileResponse, CompanyKeyFeatureResponse
)

logger = logging.getLogger(__name__)


class OrganizationService:
    """Service for organization CRUD operations - Firestore compatible."""

    _BUCKETED_STORAGE_PATH_QUERIES: Tuple[Tuple[str, str, Tuple[str, ...], str], ...] = (
        (
            "organization_videos",
            """
            SELECT
                supabase_bucket_name,
                supabase_storage_path,
                source_dom_recording_path,
                source_dom_audio_path
            FROM organization_videos
            WHERE organization_id = :org_id
            """,
            ("supabase_storage_path", "source_dom_recording_path", "source_dom_audio_path"),
            "supabase_bucket_name",
        ),
    )

    _STORAGE_PATH_QUERIES: Tuple[Tuple[str, str], ...] = (
        ("knowledge_assets", "SELECT storage_path FROM organization_knowledge_assets WHERE organization_id = :org_id"),
        ("presentation_decks", "SELECT storage_path FROM presentation_decks WHERE organization_id = :org_id"),
        ("walkthroughs", "SELECT video_storage_path FROM walkthroughs WHERE organization_id = :org_id"),
        (
            "video_segments",
            """
            SELECT vs.thumbnail_storage_path, vs.clip_storage_path
            FROM video_segments vs
            JOIN organization_videos ov ON ov.id = vs.organization_video_id
            WHERE ov.organization_id = :org_id
            """,
        ),
        ("demo_recording_sessions", "SELECT raw_audio_path FROM demo_recording_sessions WHERE organization_id = :org_id"),
    )

    _STORAGE_URL_QUERIES: Tuple[Tuple[str, str], ...] = (
        ("session_recordings", "SELECT audio_recording_url FROM session_recordings WHERE organization_id = :org_id"),
    )
    
    def __init__(self, session: AsyncSession, storage_service: Optional[Any] = None):
        self.session = session
        self.organization_repository = OrganizationRepository(session)
        self.organization_members_repository = OrganizationMemberRepository(session)
        self.organization_invitation_repository = OrganizationInvitationRepository(session)
        self.hyperspell_credential_repository = HyperspellCredentialRepository(session)
        self.company_profile_repository = CompanyProfileRepository(session)
        self.user_repository = UserRepository(session)
        self._storage_service = storage_service

    def _get_storage_service(self) -> Any:
        if self._storage_service is None:
            from storage.service import StorageService

            self._storage_service = StorageService()
        return self._storage_service

    async def _collect_organization_storage_paths(self, org_id: str, storage_service: Any) -> Tuple[List[str], Dict[str, List[str]]]:
        """Collect explicit object paths before DB cascade removes org-owned rows."""
        paths: List[str] = []
        paths_by_bucket: Dict[str, List[str]] = {}

        for label, query, path_columns, bucket_column in self._BUCKETED_STORAGE_PATH_QUERIES:
            try:
                result = await self.session.execute(text(query), {"org_id": org_id})
                for row in result.mappings():
                    bucket_name = str(row.get(bucket_column) or storage_service.bucket_name)
                    bucket_paths = paths_by_bucket.setdefault(bucket_name, [])
                    for column_name in path_columns:
                        value = row.get(column_name)
                        if value:
                            raw_value = str(value)
                            path = storage_service.try_extract_path_from_url(raw_value) or raw_value
                            bucket_paths.append(path)
            except Exception as exc:
                logger.warning("Failed to collect %s storage paths for org %s: %s", label, org_id, exc)

        for label, query in self._STORAGE_PATH_QUERIES:
            try:
                result = await self.session.execute(text(query), {"org_id": org_id})
                for row in result.mappings():
                    for value in row.values():
                        if value:
                            raw_value = str(value)
                            path = storage_service.try_extract_path_from_url(raw_value) or raw_value
                            paths.append(path)
            except Exception as exc:
                logger.warning("Failed to collect %s storage paths for org %s: %s", label, org_id, exc)

        for label, query in self._STORAGE_URL_QUERIES:
            try:
                result = await self.session.execute(text(query), {"org_id": org_id})
                for row in result.mappings():
                    for value in row.values():
                        path = storage_service.try_extract_path_from_url(str(value)) if value else None
                        if path:
                            paths.append(path)
            except Exception as exc:
                logger.warning("Failed to collect %s storage URLs for org %s: %s", label, org_id, exc)

        default_paths = list(dict.fromkeys(path.strip("/") for path in paths if path and path.strip("/")))
        bucketed_paths = {
            bucket_name: list(dict.fromkeys(path.strip("/") for path in bucket_paths if path and path.strip("/")))
            for bucket_name, bucket_paths in paths_by_bucket.items()
        }
        return default_paths, bucketed_paths

    async def _cleanup_organization_storage(self, org_id: str) -> None:
        """Best-effort storage cleanup; deletion of DB rows remains authoritative."""
        try:
            storage_service = self._get_storage_service()
            explicit_paths, explicit_paths_by_bucket = await self._collect_organization_storage_paths(org_id, storage_service)
            deleted_count = await storage_service.delete_organization_files(
                org_id,
                explicit_paths=explicit_paths,
                explicit_paths_by_bucket=explicit_paths_by_bucket,
            )
            logger.info("Deleted %d storage objects for organization %s", deleted_count, org_id)
        except Exception as exc:
            logger.warning("Storage cleanup failed for organization %s: %s", org_id, exc)
    
    def _convert_company_profile_to_schema(self, company_profile) -> Optional[CompanyProfileResponse]:
        """Convert CompanyProfile model to Pydantic schema."""
        if not company_profile:
            return None
        
        key_features = []
        if company_profile.key_features:
            key_features = [
                CompanyKeyFeatureResponse(
                    id=str(kf.id),
                    feature_text=kf.feature_text,
                    display_order=kf.display_order
                )
                for kf in sorted(company_profile.key_features, key=lambda x: x.display_order)
            ]
        
        return CompanyProfileResponse(
            id=str(company_profile.id),
            organization_id=str(company_profile.organization_id),
            company_name=company_profile.company_name,
            product=company_profile.product,
            summary=company_profile.summary,
            tone_guide=company_profile.tone_guide,
            help_center_url=company_profile.help_center_url,
            key_features=key_features,
            created_at=company_profile.created_at
        )
    
    async def create_organization(
        self, 
        request: OrganizationCreate,
        current_user_id: str
    ) -> OrganizationResponse:
        """Create a new organization - Firestore compatible."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        # Prepare organization data
        org_data = {
            'name': request.name,
            'created_by_user_id': str(user.id),
            #'member_ids': [str(user.id)],  # Creator is first member
            'company_url': request.company_url
        }
        
        # Remove None values
        org_data = {k: v for k, v in org_data.items() if v is not None}
        
        organization = await self.organization_repository.create_organization(org_data)
        
        await self.organization_members_repository.add_user_to_organization(str(user.id), str(organization.id), "owner")
        
        return OrganizationResponse(
            id=str(organization.id),
            name=organization.name,
            created_by=str(organization.created_by_user_id),
            created_at=organization.created_at,
        )
    
    async def get_organization(self, org_id: str, current_user_id: str) -> Optional[OrganizationResponse]:
        """Get organization by ID - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            return None
        
        hyperspell = await self.hyperspell_credential_repository.get_by_organization_id(org_id)
        company = await self.company_profile_repository.get_by_organization_id(org_id)
        
        return OrganizationResponse(
            id=str(organization.id),
            name=organization.name,
            created_by=str(organization.created_by_user_id),
            created_at=organization.created_at,
            company_url=organization.company_url,
            company=self._convert_company_profile_to_schema(company),
            logo_url=organization.logo_url,
            support_email=organization.support_email,
            platform_resources=organization.platform_resources,
            hyperspell=(OrganizationHyperspellCredential(
                user_token=hyperspell.user_token,
                token_expires_at=hyperspell.token_expires_at
            ) if hyperspell is not None else None)
        )
    
    async def update_organization(
        self, 
        org_id: str, 
        request: OrganizationUpdate,
        current_user_id: str
    ) -> Optional[OrganizationResponse]:
        """Update organization - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            return None
        
        # Check if user is admin (creator or admin role)
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # Prepare update data
        update_data = {}
        if request.name is not None:
            update_data['name'] = request.name
        if request.logo_url is not None:
            update_data['logo_url'] = request.logo_url
        if request.support_email is not None:
            update_data['support_email'] = request.support_email
        if request.platform_resources is not None:
            update_data['platform_resources'] = request.platform_resources
        #if request.company is not None:
        #    update_data['company'] = request.company
        if request.removeHyperspell:
            await self.hyperspell_credential_repository.delete_by_organization_id(org_id)
        if request.hyperspell is not None:
            # Extract hyperspell credentials from request
            organization_id = org_id
            user_token = request.hyperspell.user_token
            token_expires_at = request.hyperspell.token_expires_at
            
            # Update hyperspell credentials table
            if user_token:
                await self.hyperspell_credential_repository.create_or_update_credential(
                    organization_id=organization_id,
                    user_token=user_token,
                    token_expires_at=token_expires_at
                )
            
        if not update_data:
            # No updates to make
            return await self.get_organization(org_id, current_user_id)
        
        updated_org = await self.organization_repository.update_organization(org_id, update_data)
        if not updated_org:
            return None
        
        return OrganizationResponse(
            id=str(updated_org.id),
            name=updated_org.name,
            created_at=updated_org.created_at,
            created_by=str(updated_org.created_by_user_id)
        )
    
    async def delete_organization(self, org_id: str, current_user_id: str) -> OrganizationDeleteResponse:
        """Delete organization with cascading deletion - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        await self._cleanup_organization_storage(org_id)

        # Delete the organization (DB-level constraints cascade to related entities)
        success = await self.organization_repository.delete_organization(org_id)
        
        if not success:
            raise RuntimeError(f"Failed to delete organization with ID {org_id}")
        
        return OrganizationDeleteResponse(
            message="Organization deleted successfully",
            deleted_id=org_id
        )
    
    async def list_user_organizations(self, current_user_id: str) -> OrganizationListResponse:
        """List organizations for current user - Firestore compatible."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        #organizations = await self.organization_repository.get_by_member_id(str(user.id))
        memberships = await self.organization_members_repository.get_user_organizations(str(user.id))
        
        # Convert to response format
        org_responses = []
        for membership in memberships:
            hyperspell = await self.hyperspell_credential_repository.get_by_organization_id(membership.organization_id)
            org_responses.append(OrganizationResponse(
                id=str(membership.organization.id),
                name=membership.organization.name,
                logo_url=membership.organization.logo_url,
                support_email=membership.organization.support_email,
                created_by=str(membership.organization.created_by_user_id),
                created_at=membership.organization.created_at,
                hyperspell_api_key=(hyperspell.user_token if hyperspell is not None else None),
                hyperspell=(OrganizationHyperspellCredential(
                    user_token=hyperspell.user_token,
                    token_expires_at=hyperspell.token_expires_at
                ) if hyperspell is not None else None)
                # member_ids will use default empty list - would need eager loading to populate
                #platform_resources=membership.organization.platform_resources,
                # company will use default None - would need eager loading to populate
            ))
        
        return OrganizationListResponse(
            organizations=org_responses,
            total=len(org_responses)
        )
    
    async def get_organization_members(
        self, 
        org_id: str, 
        current_user_id: str
    ) -> OrganizationMemberListResponse:
        """Get organization members with user details - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if user is a member of the organization
        is_member = await self.organization_members_repository.is_user_organization_member(str(user.id), org_id)
        if not is_member:
            raise ValueError("User does not have access to this organization")
        
        # Get all organization members through the repository
        org_memberships = await self.organization_members_repository.get_organization_members(org_id)
        
        # Convert to response format
        members = []
        for membership in org_memberships:
            members.append(OrganizationMemberResponse(
                id=str(membership.id),
                organization_id=str(membership.organization_id),
                user_id=str(membership.user_id),
                role=membership.role,
                joined_at=membership.joined_at,
                display_name=membership.user.display_name if membership.user else None,
                email=membership.user.email if membership.user else None,
                photo_url=membership.user.photo_url if membership.user else None
            ))
        
        return OrganizationMemberListResponse(
            members=members,
            total=len(members)
        )
    
    async def create_invitation(
        self, 
        org_id: str, 
        request: OrganizationInvitationCreate,
        current_user_id: str
    ) -> OrganizationInvitationResponse:
        """Create organization invitation - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # Check if user is already a member
        existing_user = await self.user_repository.get_by_email(request.email)
        if existing_user:
            isMember = await self.organization_members_repository.is_user_organization_member(str(existing_user.id), org_id)
            if isMember:
                raise ValueError("User is already a member of this organization")

        # Cancel any existing active (pending or expired) invitations for this email+org to avoid duplicates
        await self.organization_invitation_repository.cancel_active_invitations(
            organization_id=org_id,
            email=request.email
        )

        # Create invitation using the repository's dedicated method
        expires_at = datetime.now(timezone.utc) + timedelta(days=7)
        invitation = await self.organization_invitation_repository.create_invitation(
            organization_id=org_id,
            email=request.email,
            role=request.role,
            invited_by=str(user.id),
            expires_at=expires_at
        )
        
        # Send invitation link using Supabase
        try:
            await self._send_invitation_email(
                request.email,
                invitation.token,
                organization,
                user_already_exists=existing_user is not None
            )
        except Exception as e:
            print(f"Failed to send invitation email: {e}")
            await self.organization_invitation_repository.delete(str(invitation.id))
            raise e
        
        return OrganizationInvitationResponse(
            id=str(invitation.id),
            organization_id=str(invitation.organization_id),
            email=invitation.email,
            role=invitation.role,
            invited_by=str(invitation.invited_by),
            status=invitation.status,
            token=invitation.token,
            invited_at=invitation.invited_at,
            expires_at=invitation.expires_at
        )
    
    def _is_invitation_expired(self, invitation) -> bool:
        """Check if an invitation has expired based on expires_at or invited_at fallback."""
        now = datetime.now(timezone.utc)
        if invitation.expires_at:
            expires_at = invitation.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            return now > expires_at
        elif invitation.invited_at:
            expiry_time = invitation.invited_at + timedelta(days=7)
            if expiry_time.tzinfo is None:
                expiry_time = expiry_time.replace(tzinfo=timezone.utc)
            return now > expiry_time
        return False

    async def _check_and_expire_invitation(self, invitation) -> None:
        """Check if invitation is expired and update status if needed. Raises ValueError if expired."""
        if invitation.status != 'pending':
            raise ValueError("Invitation is no longer valid")
        if self._is_invitation_expired(invitation):
            await self.organization_invitation_repository.update_invitation_status(
                str(invitation.id), 'expired'
            )
            raise ValueError("Invitation has expired")

    async def accept_invitation(
        self, 
        org_id: str, 
        request: OrganizationInvitationAccept,
        current_user_id: str
    ) -> OrganizationResponse:
        """Accept organization invitation - Firestore compatible."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        # Get invitation
        invitation = await self.organization_invitation_repository.get_by_id(request.invitation_id)
        if not invitation:
            raise ValueError("Invitation not found")
        
        await self._check_and_expire_invitation(invitation)
        
        if invitation.email != user.email:
            raise ValueError("Invitation email does not match user email")
        
        # Add user to organization
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Add member to organization
        member_ids = organization.member_ids or []
        if str(user.id) not in member_ids:
            member_ids.append(str(user.id))
            await self.organization_repository.update_organization(org_id, {'member_ids': member_ids})
        if not await self.organization_members_repository.is_user_organization_member(
            str(user.id),
            str(org_id),
        ):
            await self.organization_members_repository.add_user_to_organization(
                str(user.id),
                str(org_id),
                invitation.role or "member",
            )
        
        # Update invitation status
        await self.organization_invitation_repository.update_invitation_status(
            request.invitation_id, 
            'accepted'
        )
        
        # Return updated organization
        updated_org = await self.organization_repository.get_by_id(org_id)
        return OrganizationResponse(
            id=str(updated_org.id),
            name=updated_org.name,
            logo_url=updated_org.logo_url,
            support_email=updated_org.support_email,
            created_by=str(updated_org.created_by_user_id) if updated_org.created_by_user_id else None,
            created_at=updated_org.created_at,
            member_ids=updated_org.member_ids or [],
            platform_resources=updated_org.platform_resources,
            company=updated_org.company,
        )
    
    async def accept_invitation_by_token(
        self, 
        request: OrganizationInvitationAcceptByToken,
        current_user_id: str
    ) -> OrganizationResponse:
        """Accept organization invitation by token - Firestore compatible."""
        # Get user to verify existence
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        # Get invitation by token
        invitation = await self.organization_invitation_repository.get_by_token(request.token)
        if not invitation:
            raise ValueError("Invalid invitation token")
        
        await self._check_and_expire_invitation(invitation)
        
        if invitation.email != request.user_email or request.user_email != user.email:
            raise ValueError("Invitation email does not match")
        
        # Add user to organization
        organization = await self.organization_repository.get_by_id(invitation.organization_id)
        if not organization:
            raise ValueError("Organization not found")
        
        # Add member to organization
        member_ids = organization.member_ids or []
        if str(user.id) not in member_ids:
            member_ids.append(str(user.id))
            await self.organization_repository.update_organization(
                invitation.organization_id, 
                {'member_ids': member_ids}
            )
        if not await self.organization_members_repository.is_user_organization_member(
            str(user.id),
            str(invitation.organization_id),
        ):
            await self.organization_members_repository.add_user_to_organization(
                str(user.id),
                str(invitation.organization_id),
                invitation.role or "member",
            )
        
        # Update invitation status
        await self.organization_invitation_repository.update_invitation_status(
            str(invitation.id), 
            'accepted'
        )
        
        # Return updated organization
        updated_org = await self.organization_repository.get_by_id(invitation.organization_id)
        return OrganizationResponse(
            id=str(updated_org.id),
            name=updated_org.name,
            logo_url=updated_org.logo_url,
            support_email=updated_org.support_email,
            created_by=str(updated_org.created_by_user_id) if updated_org.created_by_user_id else None,
            created_at=updated_org.created_at,
            member_ids=updated_org.member_ids or [],
            platform_resources=updated_org.platform_resources,
            company=updated_org.company,
            hyperspell_api_key=updated_org.hyperspell_api_key
        )
    
    async def validate_invitation(self, token: str) -> InvitationValidationResponse:
        """Validate invitation token with security checks."""
        # Input sanitization - token should be a string
        if not token or not isinstance(token, str):
            return InvitationValidationResponse(
                valid=False,
                invitation=None
            )
        
        try:
            invitation = await self.organization_invitation_repository.get_by_token(token)
            
            # Check if invitation exists and is pending
            if not invitation or invitation.status != 'pending':
                return InvitationValidationResponse(
                    valid=False,
                    invitation=None
                )
            
            # Check if invitation has expired
            if self._is_invitation_expired(invitation):
                await self.organization_invitation_repository.update_invitation_status(
                    str(invitation.id), 
                    'expired'
                )
                return InvitationValidationResponse(
                    valid=False,
                    invitation=None
                )
            
            # Verify the organization still exists
            organization = await self.organization_repository.get_by_id(invitation.organization_id)
            if not organization:
                return InvitationValidationResponse(
                    valid=False,
                    invitation=None
                )
            
            # Check if user already exists
            existing_user = await self.user_repository.get_by_email(invitation.email)
            user_exists = existing_user is not None

            # Don't include the actual token in the response for security
            invitation_response = OrganizationInvitationResponse(
                id=str(invitation.id),
                organization_id=str(invitation.organization_id),
                email=invitation.email,
                role=invitation.role,
                invited_by=str(invitation.invited_by),
                status=invitation.status,
                token="***",  # Masked token for security
                invited_at=invitation.invited_at,
                expires_at=invitation.expires_at
            )

            return InvitationValidationResponse(
                valid=True,
                invitation=invitation_response,
                user_exists=user_exists
            )
            
        except Exception as e:
            # Log security-related errors but don't expose details
            print(f"[SECURITY] Invitation validation failed for token: {token[:10]}... Error: {str(e)}")
            return InvitationValidationResponse(
                valid=False,
                invitation=None
            )
    
    async def list_organization_invitations(
        self, 
        org_id: str, 
        current_user_id: str
    ) -> OrganizationInvitationListResponse:
        """List organization invitations including pending and expired."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if user is admin
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # Fetch both pending and expired invitations
        invitations = await self.organization_invitation_repository.get_by_organization_id_multi_status(
            org_id, statuses=["pending", "expired"]
        )
        
        now = datetime.now(timezone.utc)
        
        # Convert to response format, auto-expiring pending invitations past their expires_at
        invitation_responses = []
        for invitation in invitations:
            status = invitation.status
            
            # Auto-expire pending invitations that have passed their expiry
            if status == "pending" and self._is_invitation_expired(invitation):
                await self.organization_invitation_repository.update_invitation_status(
                    str(invitation.id), "expired"
                )
                status = "expired"
            
            invitation_responses.append(OrganizationInvitationResponse(
                id=str(invitation.id),
                organization_id=str(invitation.organization_id),
                email=invitation.email,
                role=invitation.role,
                invited_by=str(invitation.invited_by),
                status=status,
                token=invitation.token,
                invited_at=invitation.invited_at,
                expires_at=invitation.expires_at
            ))
        
        return OrganizationInvitationListResponse(
            invitations=invitation_responses,
            total=len(invitation_responses)
        )
    
    async def revoke_invitation(
        self,
        org_id: str,
        email: str,
        current_user_id: str
    ) -> None:
        """Revoke an active (pending or expired) organization invitation."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")

        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")

        # Check if user is admin
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")

        # Cancel pending or expired invitations for this email+org
        cancelled_count = await self.organization_invitation_repository.cancel_active_invitations(
            organization_id=org_id,
            email=email
        )

        if cancelled_count == 0:
            raise ValueError("No active invitation found for this email")

    async def add_member(
        self, 
        org_id: str, 
        request: AddMemberRequest,
        current_user_id: str
    ) -> OrganizationMemberResponse:
        """Add member to organization - Firestore compatible."""
        # Get current user to verify access
        current_user = await self.user_repository.get_by_id(current_user_id)
        if not current_user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        role = await self.organization_members_repository.get_user_role_in_organization(current_user_id, str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # Get user to add
        user_to_add = await self.user_repository.get_by_id(request.user_id)
        if not user_to_add:
            raise ValueError(f"User with ID {request.user_id} not found")
        
        # Check if user is already a member
        member_ids = organization.member_ids or []
        if str(user_to_add.id) in member_ids:
            raise ValueError("User is already a member of this organization")
        
        # Add member to organization
        member_ids.append(str(user_to_add.id))
        await self.organization_repository.update_organization(org_id, {'member_ids': member_ids})
        
        return OrganizationMemberResponse(
            id=str(user_to_add.id),
            organization_id=org_id,
            user_id=user_to_add.firebase_uid,
            role=request.role,
            joined_at=datetime.now(timezone.utc),
            display_name=user_to_add.display_name,
            email=user_to_add.email,
            photo_url=user_to_add.photo_url
        )
    
    async def remove_member(
        self, 
        org_id: str, 
        member_user_id: str,
        current_user_id: str
    ) -> OrganizationDeleteResponse:
        """Remove member from organization - Firestore compatible."""
        # Get current user to verify access
        current_user = await self.user_repository.get_by_id(current_user_id)
        if not current_user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if current user is admin or removing themselves
        role = await self.organization_members_repository.get_user_role_in_organization(str(current_user.id), str(organization.id))
        is_self_removal = current_user.id == member_user_id
        if  not role or role not in ["admin", "owner"] or is_self_removal:
            raise ValueError("User does not have permission to remove this member")
        
        # Get user to remove
        user_to_remove = await self.user_repository.get_by_id(member_user_id)
        if not user_to_remove:
            raise ValueError(f"User with ID {member_user_id} not found")
        
        # Remove member from organization
        await self.organization_members_repository.remove_user_from_organization(member_user_id, org_id)
        
        return OrganizationDeleteResponse(
            message="Member removed successfully",
            deleted_id=str(user_to_remove.id)
        )
    
    async def update_member_role(
        self, 
        org_id: str, 
        member_user_id: str,
        request: UpdateMemberRoleRequest,
        current_user_id: str
    ) -> OrganizationMemberResponse:
        """Update member role (admin/owner only)."""
        # Get current user to verify access
        current_user = await self.user_repository.get_by_id(current_user_id)
        if not current_user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if current user is admin or owner (consistent with other admin operations)
        role = await self.organization_members_repository.get_user_role_in_organization(str(current_user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")

        # Only allow setting role to 'admin' or 'member'
        if request.role not in ["admin", "member"]:
            raise ValueError("Role must be 'admin' or 'member'. Owner is reserved for the organization creator.")

        # Prevent self-demotion
        if str(current_user.id) == str(member_user_id):
            raise ValueError("Cannot change your own role")

        # Get user to update
        user_to_update = await self.user_repository.get_by_id(member_user_id)
        if not user_to_update:
            raise ValueError(f"User with ID {member_user_id} not found")

        # Check if target user is a member of the organization
        target_membership = await self.organization_members_repository.get_user_role_in_organization(str(user_to_update.id), str(organization.id))
        if not target_membership:
            raise ValueError("User is not a member of this organization")

        # Cannot change creator/owner role
        if str(organization.created_by_user_id) == str(user_to_update.id):
            raise ValueError("Cannot change organization creator role")
        
        # Persist the role change
        updated_membership = await self.organization_members_repository.update_user_organization_role(
            str(user_to_update.id), str(organization.id), request.role
        )
        if not updated_membership:
            raise ValueError("Failed to update member role")
        
        return OrganizationMemberResponse(
            id=str(updated_membership.id),
            organization_id=str(updated_membership.organization_id),
            user_id=str(updated_membership.user_id),
            role=updated_membership.role,
            joined_at=updated_membership.joined_at,
            display_name=user_to_update.display_name,
            email=user_to_update.email,
            photo_url=user_to_update.photo_url
        )
    
    async def upload_logo(
        self, 
        org_id: str, 
        file: UploadFile,
        current_user_id: str
    ) -> OrganizationLogoUploadResponse:
        """Upload organization logo to Supabase Storage."""
        from services.storage_service import storage_service
        
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if user is admin (use role-based check, same as other admin operations)
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")

        try:
            # Upload to Supabase Storage
            logo_url = await storage_service.upload_organization_logo(org_id, file)
            
            # Update organization record with new logo URL
            await self.organization_repository.update_organization(org_id, {"logo_url": logo_url})
            
            return OrganizationLogoUploadResponse(
                logo_url=logo_url,
                message="Organization logo uploaded successfully"
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to upload logo: {str(e)}")
    
    async def update_company_data(
        self, 
        org_id: str, 
        request: OrganizationCompanyUpdate,
        current_user_id: str
    ) -> OrganizationResponse:
        """Update organization company data - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # Update company profile and key features
        await self.company_profile_repository.create_or_update_company_profile(
            org_id, 
            request.company_data
        )
        
        return OrganizationResponse(
            id=str(organization.id),
            name=organization.name,
            created_by=str(organization.created_by_user_id),
            created_at=organization.created_at,
        )
    
    async def generate_company_context(
        self, 
        org_id: str, 
        request: OrganizationCompanyContextGenerate,
        current_user_id: str
    ) -> OrganizationResponse:
        """Generate company context from URL - Firestore compatible."""
        # Get user to verify access
        user = await self.user_repository.get_by_id(current_user_id)
        if not user:
            raise ValueError(f"User with ID {current_user_id} not found")
        
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError(f"Organization with ID {org_id} not found")
        
        # Check if user is admin
        role = await self.organization_members_repository.get_user_role_in_organization(str(user.id), str(organization.id))
        if not role or role not in ["admin", "owner"]:
            raise ValueError("User does not have admin access to this organization")
        
        # TODO: Implement company context generation from URL
        # This would typically involve web scraping or API calls to gather company information
        
        # For now, just update the company URL
        updated_org = await self.organization_repository.update_organization(
            org_id, 
            {"company_url": request.url}
        )
        
        if not updated_org:
            raise RuntimeError("Failed to update organization with company URL")
        
        hyperspell = await self.hyperspell_credential_repository.get_by_organization_id(org_id)
        
        return OrganizationResponse(
            id=str(organization.id),
            name=organization.name,
            created_by=str(organization.created_by_user_id),
            created_at=organization.created_at,
            hyperspell=(OrganizationHyperspellCredential(
                user_token=hyperspell.user_token,
                token_expires_at=hyperspell.token_expires_at
            ) if hyperspell is not None else None)
        )
    
    async def _send_invitation_email(
        self,
        email: str,
        token: str,
        organization: Organization,
        user_already_exists: bool = False
    ) -> None:
        """Send organization invitation email using Supabase or custom email."""
        try:
            # Initialize Supabase Auth service
            supabase_auth = SupabaseAuthService()

            # Get frontend URL for redirect
            frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")

            # Create redirect URL to the invitation acceptance page
            redirect_url = f"{frontend_url}/invitation?token={token}"

            print(f"Attempting to send invitation to {email} with redirect URL: {redirect_url}")
            print(f"User already exists in Supabase: {user_already_exists}")

            if user_already_exists:
                # For existing users, send a magic link via Supabase
                print(f"User {email} already exists. Sending magic link invitation...")
                await supabase_auth.send_magic_link_to_existing_user(
                    email=email,
                    redirect_url=redirect_url
                )
                print(f"Magic link invitation sent to {email} for organization {organization.name}")
            else:
                # For new users, use Supabase invite which creates account + sends email
                invitation_result = await supabase_auth.invite_user_by_email(
                    email=email,
                    redirect_url=redirect_url
                )

                print(f"Invitation email sent successfully via Supabase to {email} for organization {organization.name}")
                print(f"Supabase user ID: {invitation_result.get('user_id', 'N/A')}")

        except Exception as e:
            print(f"Failed to send invitation email to {email}: {e}")
            import traceback
            traceback.print_exc()
            raise e
    
    async def accept_invitation_supabase(
        self,
        email: str,
        org_id: str, 
        role: str,
        user_info: dict
    ) -> OrganizationResponse:
        """Accept organization invitation via Supabase authentication."""
        # Find pending invitation
        invitation = await self.organization_invitation_repository.get_pending_invitation_by_email_and_org(
            email, org_id
        )
        if not invitation:
            raise ValueError("No pending invitation found for this email and organization")
        
        await self._check_and_expire_invitation(invitation)
        
        if invitation.role != role:
            raise ValueError("Role mismatch in invitation")
        
        # Get or create user based on Supabase user info
        user = await self.user_repository.get_by_email(email)
        if not user:
            # Create user if doesn't exist
            from auth.schemas import UserCreate
            user_create = User(
                email=email,
                display_name=user_info.get("email", email).split("@")[0]  # Use email prefix as display name
            )
            user = await self.user_repository.create(user_create)
        
        # Get organization
        organization = await self.organization_repository.get_by_id(org_id)
        if not organization:
            raise ValueError("Organization not found")
        
        # Add user to organization
        await self.organization_members_repository.add_user_to_organization(
            user_id=str(user.id),
            organization_id=org_id,
            role=role
        )
        
        # Mark invitation as accepted
        await self.organization_invitation_repository.update_invitation_status(
            invitation.id, 
            status="accepted",
            accepted_at=datetime.now(timezone.utc)
        )
        
        print(f"Invitation accepted successfully for {email} to organization {organization.name}")
        
        return OrganizationResponse(
            id=str(organization.id),
            name=organization.name,
            created_by=str(organization.created_by_user_id),
            created_at=organization.created_at
        )
