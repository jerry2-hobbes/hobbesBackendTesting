"""
FastAPI dependencies for authentication.
"""

from typing import Optional
from uuid import UUID
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from .session_dependency import get_session
from .services import AuthService
from .schemas import UserResponse

security = HTTPBearer()


async def get_auth_service(session: AsyncSession = Depends(get_session)) -> AuthService:
    """Get authentication service."""
    return AuthService(session)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    auth_service: AuthService = Depends(get_auth_service)
) -> UserResponse:
    """Get current authenticated user and extend session based on activity."""
    token = credentials.credentials
    
    # First validate the session against database records
    # This also automatically updates last_activity timestamp in validate_session()
    session_info = await auth_service.validate_session_token(token)
    
    if not session_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Session is valid and last_activity has been updated automatically
    # Now get user data using validated session
    user = await auth_service.get_current_user(token)
    
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Optional: Check if session is close to expiry and could benefit from extension
    # This is already handled by the automatic last_activity update in validate_session()
    
    return user


async def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    auth_service: AuthService = Depends(get_auth_service)
) -> Optional[UserResponse]:
    """Get current user if authenticated, None otherwise."""
    if not credentials:
        return None
    
    token = credentials.credentials
    return await auth_service.get_current_user(token)


def require_organization_access(required_role: str = "member"):
    """Dependency to require organization access with specific role."""
    async def _check_organization_access(
        org_id: UUID,
        current_user: UserResponse = Depends(get_current_user)
    ) -> UserResponse:
        # Check if user belongs to the organization
        user_org = None
        for org in current_user.organizations:
            if org.get("organization_id") == str(org_id):
                user_org = org
                break
        
        if not user_org:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have access to this organization"
            )
        
        # Check role if required
        if required_role == "admin" and user_org.get("role") != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You need admin access to perform this action"
            )
        
        return current_user
    
    return _check_organization_access


def user_has_org_access(current_user: UserResponse, organization_id: str) -> bool:
    """Check if user belongs to the organization."""
    org_str = str(organization_id)
    try:
        memberships = current_user.organizations or []
    except Exception:
        memberships = []
    for membership in memberships:
        if (membership or {}).get("organization_id") == org_str:
            return True
    return False


def ensure_user_org_access(current_user: UserResponse, organization_id: str) -> None:
    """Raise 403 if user does not belong to the organization."""
    if not user_has_org_access(current_user, organization_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this organization",
        )
