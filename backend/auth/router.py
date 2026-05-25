"""
Authentication API router.
"""

from typing import Dict, Any
from uuid import UUID
import logging
from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.ext.asyncio import AsyncSession
from .services import AuthService
from .dependencies import get_auth_service, get_current_user
from .schemas import (
    UserCreate,
    UserSignIn,
    UserGoogleSignIn,
    GoogleOAuthUrlRequest,
    GoogleOAuthCallbackRequest,
    UserResponse,
    UserUpdate,
    PasswordReset,
    PasswordResetConfirm,
    SupabasePasswordUpdate,
    AuthResponse,
    ExtensionAuthTokenCreate,
    ExtensionAuthTokenResponse,
    ExtensionAuthTokenConsume,
    ExtensionAuthTokenConsumeResponse,
    ErrorResponse
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
logger = logging.getLogger(__name__)


@router.post("/signup", response_model=AuthResponse)
async def sign_up(
    user_create: UserCreate,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Sign up with email and password."""
    try:
        result = await auth_service.sign_up(user_create)
        return AuthResponse(**result)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create account"
        )




@router.post("/signin", response_model=AuthResponse)
async def sign_in(
    user_signin: UserSignIn,
    request: Request,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Sign in with email and password."""
    try:
        # Extract IP address and user agent from request
        ip_address = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent")
        
        result = await auth_service.sign_in(
            user_signin.email, 
            user_signin.password,
            ip_address=ip_address,
            user_agent=user_agent
        )
        return AuthResponse(**result)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e)
        )
    except Exception as e:
        logger.exception("Email sign-in failed for %s", user_signin.email)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to sign in"
        )


@router.post("/signin/google", response_model=AuthResponse)
async def sign_in_with_google(
    google_signin: UserGoogleSignIn,
    request: Request,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Sign in with Google OAuth."""
    try:
        ip_address = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent")

        result = await auth_service.sign_in_with_google(
            google_signin.google_token,
            google_signin.invitation_token,
            google_signin.context,
            ip_address=ip_address,
            user_agent=user_agent
        )
        return AuthResponse(**result)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.exception("Google token sign-in failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to sign in with Google"
        )


@router.post("/google/url")
async def get_google_oauth_url(
    url_request: GoogleOAuthUrlRequest,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Get Google OAuth URL using API Key and Secret."""
    try:
        oauth_url = await auth_service.get_google_oauth_url(
            url_request.redirect_url,
            url_request.invitation_token,
            url_request.context
        )
        return {"url": oauth_url}
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate OAuth URL"
        )


@router.post("/google/callback", response_model=AuthResponse)
async def handle_google_oauth_callback(
    callback_request: GoogleOAuthCallbackRequest,
    request: Request,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Handle Google OAuth callback using API Key and Secret."""
    try:
        ip_address = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent")

        result = await auth_service.handle_google_oauth_callback(
            callback_request.code,
            callback_request.redirect_uri,
            callback_request.state,
            callback_request.context,
            ip_address=ip_address,
            user_agent=user_agent
        )
        return AuthResponse(**result)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.exception(
            "Google OAuth callback failed (redirect_uri=%s, context=%s)",
            callback_request.redirect_uri,
            callback_request.context,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to handle OAuth callback"
        )


@router.post("/logout")
async def logout(
    request: Request,
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Logout by revoking current session."""
    try:
        # Extract token from Authorization header
        auth_header = request.headers.get("authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="No valid authorization token provided"
            )
        
        token = auth_header.split(" ")[1]
        success = await auth_service.logout(token)
        
        if success:
            return {"message": "Logged out successfully"}
        else:
            return {"message": "Session already expired or invalid"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to logout"
        )


@router.post("/logout-all")
async def logout_all_sessions(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Logout from all sessions."""
    try:
        revoked_count = await auth_service.logout_all_sessions(current_user.id)
        return {"message": f"Logged out from {revoked_count} sessions"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to logout from all sessions"
        )


@router.get("/sessions")
async def get_user_sessions(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Get active sessions for current user."""
    try:
        sessions = await auth_service.get_user_sessions(current_user.id)
        return {"sessions": sessions}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve sessions"
        )


@router.get("/login-attempts")
async def get_login_attempts(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
    limit: int = 50
):
    """Get login attempts for current user."""
    try:
        attempts = await auth_service.get_user_login_attempts(current_user.id, limit)
        return {"login_attempts": attempts}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve login attempts"
        )


@router.get("/lockout-history")
async def get_lockout_history(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
    limit: int = 10
):
    """Get lockout history for current user."""
    try:
        lockouts = await auth_service.get_user_lockout_history(current_user.id, limit)
        return {"lockout_history": lockouts}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve lockout history"
        )


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: UserResponse = Depends(get_current_user)
):
    """Get current user information."""
    return current_user


@router.put("/me", response_model=UserResponse)
async def update_current_user(
    user_update: UserUpdate,
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Update current user information."""
    try:
        # Update user in database
        updates = user_update.model_dump(exclude_unset=True)
        if updates:
            await auth_service.user_repo.update_user(current_user.id, updates)
        
        # Return updated user data
        updated_user = await auth_service.refresh_user_data(current_user.id)
        if not updated_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        
        return updated_user
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update user"
        )


@router.post("/password/reset")
async def reset_password(
    password_reset: PasswordReset,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Request password reset via Supabase Auth."""
    try:
        success = await auth_service.supabase_auth.reset_password(password_reset.email)
        
        if success:
            return {"message": "Password reset email sent"}
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to send password reset email"
            )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to process password reset request"
        )


@router.post("/password/reset/confirm")
async def confirm_password_reset(
    password_reset_confirm: PasswordResetConfirm,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Confirm password reset with new password (requires authentication)."""
    try:
        # Use Supabase access token from user's session
        # In practice, this would come from the password reset flow
        success = await auth_service.supabase_auth.update_password(
            password_reset_confirm.token,  # This should be the Supabase access token
            password_reset_confirm.new_password
        )
        
        if success:
            return {"message": "Password updated successfully"}
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to update password"
            )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update password"
        )


@router.post("/refresh")
async def refresh_user_data(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Refresh user data."""
    try:
        updated_user = await auth_service.refresh_user_data(current_user.id)
        if not updated_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        
        return updated_user
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to refresh user data"
        )


@router.delete("/account")
async def delete_user_account(
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Delete user account and all related data."""
    try:
        success = await auth_service.delete_user_account(current_user.id)
        
        if not success:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found"
            )
        
        return {"message": "Account deleted successfully"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete account"
        )


# Extension authentication endpoints
@router.post("/extension/token", response_model=ExtensionAuthTokenResponse)
async def create_extension_auth_token(
    token_create: ExtensionAuthTokenCreate,
    current_user: UserResponse = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service)
):
    """Create extension authentication token."""
    try:
        token_data = await auth_service.create_extension_auth_token(
            current_user.id,
            token_create.organization_id
        )
        
        return ExtensionAuthTokenResponse(**token_data)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create extension token"
        )


@router.post("/extension/consume", response_model=ExtensionAuthTokenConsumeResponse)
async def consume_extension_auth_token(
    token_consume: ExtensionAuthTokenConsume,
    auth_service: AuthService = Depends(get_auth_service)
):
    """Consume extension authentication token."""
    try:
        token_data = await auth_service.consume_extension_auth_token(token_consume.token_id)
        
        if not token_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Token not found or expired"
            )
        
        return ExtensionAuthTokenConsumeResponse(**token_data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to consume extension token"
        )


@router.post("/password/update-supabase")
async def update_password_supabase(
    password_update: SupabasePasswordUpdate
):
    """Update password using Supabase access token."""
    try:
        from auth.supabase_auth import SupabaseAuthService
        
        supabase_auth = SupabaseAuthService()
        success = await supabase_auth.update_password(
            password_update.access_token,
            password_update.new_password,
            password_update.refresh_token
        )
        
        if success:
            return {"message": "Password updated successfully"}
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to update password"
            )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update password"
        )
