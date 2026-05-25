"""
Authentication and organization services.
"""

import os
import json
import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional, Dict, Any, List, TypeVar
from uuid import UUID
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from jose import JWTError, jwt
from dotenv import load_dotenv

try:
    from asyncpg.exceptions import (
        ConnectionDoesNotExistError as _AsyncpgConnectionDoesNotExistError,
    )
except Exception:  # pragma: no cover - asyncpg always available in prod
    _AsyncpgConnectionDoesNotExistError = ()  # type: ignore[assignment]
from passlib.context import CryptContext
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from google_auth_oauthlib.flow import Flow
import asyncio
from .supabase_auth import SupabaseAuthService
from .security_service import SecurityService
from .repositories import (
    UserRepository,
    OrganizationRepository,
    OrganizationMemberRepository,
    OrganizationInvitationRepository,
    ExtensionAuthTokenRepository
)
from .schemas import (
    UserCreate,
    UserResponse,
    OrganizationResponse,
    OrganizationMemberResponse,
    OrganizationInvitationResponse,
    InvitationValidation
)

load_dotenv()


def _get_int_env(name: str, default: int) -> int:
    """Return an int env var value with a safe default fallback."""
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


# Configuration - should be moved to environment variables
SECRET_KEY = os.getenv("JWT_SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = _get_int_env("JWT_DURATION_MINUTES", 60)

# Google OAuth Configuration
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

_auth_logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def _demo_auth_bypass_enabled() -> bool:
    env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
    raw_value = os.getenv("DEMO_AUTH_BYPASS", "")
    return env != "prod" and raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _is_demo_auth_token(token: str) -> bool:
    return _demo_auth_bypass_enabled() and token == os.getenv("DEMO_AUTH_TOKEN", "demo")


def _is_transient_disconnect(exc: BaseException) -> bool:
    """Return True if `exc` indicates a connection that was killed mid-flight.

    Covers Supavisor / PgBouncer killing an idle-pooled connection between
    checkout and BEGIN, and asyncpg raising its own disconnect error.
    """
    if isinstance(exc, DBAPIError) and getattr(exc, "connection_invalidated", False):
        return True
    if _AsyncpgConnectionDoesNotExistError and isinstance(
        exc, _AsyncpgConnectionDoesNotExistError
    ):
        return True
    cause = getattr(exc, "__cause__", None)
    if cause is not None and cause is not exc:
        return _is_transient_disconnect(cause)
    return False


async def _retry_once_on_disconnect(
    session: AsyncSession,
    op: Callable[[], Awaitable[_T]],
) -> _T:
    """Run `op`; on a transient disconnect error, rollback and retry once.

    SQLAlchemy invalidates the bad connection inside the pool on the first
    attempt, so the second attempt checks out a fresh one. A single retry
    is enough to absorb pooler restarts / brief saturation spikes without
    making login appear to fail.
    """
    try:
        return await op()
    except BaseException as exc:
        if not _is_transient_disconnect(exc):
            raise
        _auth_logger.warning(
            "Transient DB disconnect on auth path; retrying once",
            exc_info=exc,
        )
        try:
            await session.rollback()
        except Exception:
            # rollback may itself fail if the underlying connection is gone;
            # that's fine — the next execute will check out a fresh one.
            pass
        return await op()


class AuthService:
    """Service for authentication operations."""
    
    def __init__(self, session: AsyncSession):
        self.session = session
        self.user_repo = UserRepository(session)
        self.org_repo = OrganizationRepository(session)
        self.member_repo = OrganizationMemberRepository(session)
        self.invitation_repo = OrganizationInvitationRepository(session)
        self.extension_token_repo = ExtensionAuthTokenRepository(session)
        self.supabase_auth = SupabaseAuthService()
        self.security_service = SecurityService(session)
    
    def _hash_password(self, password: str) -> str:
        """Hash a password."""
        return pwd_context.hash(password)
    
    def _verify_password(self, plain_password: str, hashed_password: str) -> bool:
        """Verify a password."""
        return pwd_context.verify(plain_password, hashed_password)
    
    def _create_access_token(self, data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
        """Create access token."""
        to_encode = data.copy()
        if expires_delta:
            expire = datetime.now(timezone.utc) + expires_delta
        else:
            expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
        return encoded_jwt
    
    def _verify_access_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Verify and decode access token."""
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            return payload
        except JWTError:
            return None

    async def _build_auth_response(
        self,
        user: UserResponse,
        supabase_user_id: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        """Create session and response payload for authenticated users."""
        access_token = self._create_access_token({"sub": str(user.id), "supabase_id": supabase_user_id})

        session_info = await self.security_service.create_session(
            user_id=user.id,
            token=access_token,
            ip_address=ip_address,
            user_agent=user_agent
        )

        await self.security_service.record_login_attempt(
            email=user.email,
            success=True,
            ip_address=ip_address,
            user_agent=user_agent
        )

        return {
            "user": user,
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "session_id": session_info["session_id"],
            "session_expires_at": session_info["expires_at"]
        }

    async def _resolve_google_user(
        self,
        supabase_user_id: str,
        email: str,
        display_name: Optional[str],
        photo_url: Optional[str],
        invitation_token: Optional[str],
        context: str,
        is_new_supabase_user: bool
    ) -> UserResponse:
        """Link or create a user based on Google sign-in data."""
        if not supabase_user_id:
            raise ValueError("Invalid Google authentication response")
        if not email:
            raise ValueError("No email received from Google")

        invitation = None
        if invitation_token:
            validation = await self.invitation_repo.validate_invitation_token(invitation_token)
            if not validation["valid"]:
                raise ValueError("Invalid or expired invitation token")

            invitation = validation["invitation"]
            if invitation and invitation["email"] != email.lower():
                raise ValueError("Google account email does not match invitation")

        user = await self.user_repo.get_by_firebase_uid(supabase_user_id)

        if not user:
            existing_user_by_email = await self.user_repo.get_by_email(email)
            if existing_user_by_email:
                updates = {
                    "firebase_uid": supabase_user_id,
                    "display_name": display_name or existing_user_by_email.display_name,
                    "photo_url": photo_url or existing_user_by_email.photo_url
                }
                user = await self.user_repo.update_user(existing_user_by_email.id, updates)
            else:
                # Invite-only onboarding: brand-new Google users must come through
                # a valid invitation flow. Do not auto-create orgs/users on login.
                if not invitation_token:
                    raise ValueError("No account found with this Google account. Please sign up with an invitation link.")

                user_data = {
                    "firebase_uid": supabase_user_id,
                    "email": email.lower(),
                    "display_name": display_name,
                    "photo_url": photo_url,
                    "timezone": "America/New_York"
                }
                user = await self.user_repo.create_user(user_data)

        if invitation and invitation_token:
            invitation_obj = await self.invitation_repo.get_invitation_by_token(invitation_token)
            if invitation_obj:
                existing_member = await self.member_repo.get_member_by_user_and_org(
                    user.id,
                    invitation_obj.organization_id
                )
                if not existing_member:
                    await self.member_repo.add_member(
                        invitation_obj.organization_id,
                        user.id,
                        invitation_obj.role
                    )
                await self.invitation_repo.accept_invitation(invitation_obj.id)

        user_orgs = await self.member_repo.get_user_memberships(user.id)
        return UserResponse(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            created_at=user.created_at,
            updated_at=user.updated_at,
            organizations=user_orgs
        )

    def verify_access_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Public wrapper for verifying access tokens."""
        return self._verify_access_token(token)
    
    async def _create_default_organization(self, user_id: UUID, user_display_name: str, user_email: str) -> OrganizationResponse:
        """Create a default organization for new users."""
        org_name = f"{user_display_name or user_email.split('@')[0]}'s Organization"
        
        org_data = {
            "name": org_name,
            "created_by_user_id": user_id
        }
        
        org = await self.org_repo.create_organization(org_data)
        await self.member_repo.add_member(org.id, user_id, "admin")
        
        return OrganizationResponse(
            id=org.id,
            legacy_firestore_id=org.legacy_firestore_id,
            name=org.name,
            created_by_user_id=org.created_by_user_id,
            created_at=org.created_at,
            updated_at=org.updated_at,
            member_count=1
        )
    
    async def sign_up(self, user_create: UserCreate) -> Dict[str, Any]:
        """Sign up a new user with email and password."""
        if not user_create.invitation_token:
            raise ValueError("An invitation link is required to create an account.")

        # Check if email exists in our database
        if await self.user_repo.email_exists(user_create.email):
            raise ValueError("Email already registered")
        
        # Validate invitation if provided
        invitation = None
        if user_create.invitation_token:
            validation = await self.invitation_repo.validate_invitation_token(user_create.invitation_token)
            if not validation["valid"]:
                raise ValueError("Invalid or expired invitation token")
            
            invitation = validation["invitation"]
            if invitation["email"] != user_create.email.lower():
                raise ValueError("Email does not match invitation")
        
        # Create user in Supabase Auth
        supabase_user = await self.supabase_auth.sign_up_with_email(
            user_create.email, 
            user_create.password
        )
        
        # Create user in our database with Supabase user ID
        user_data = {
            "firebase_uid": supabase_user["user_id"],  # Store Supabase user ID
            "email": user_create.email.lower(),
            "display_name": user_create.display_name,
            "photo_url": user_create.photo_url,
            "timezone": user_create.timezone
        }
        
        user = await self.user_repo.create_user(user_data)
        
        # Create default organization if no invitation
        if not invitation:
            await self._create_default_organization(user.id, user.display_name, user.email)
        
        # If invitation exists, accept it
        if invitation:
            invitation_obj = await self.invitation_repo.get_invitation_by_token(user_create.invitation_token)
            if invitation_obj:
                await self.invitation_repo.accept_invitation(invitation_obj.id)
                await self.member_repo.add_member(invitation_obj.organization_id, user.id, invitation_obj.role)
        
        # Generate our own access token for API access
        access_token = self._create_access_token({"sub": str(user.id), "supabase_id": supabase_user["user_id"]})
        
        # Get user with organizations
        user_orgs = await self.member_repo.get_user_memberships(user.id)
        
        user_response = UserResponse(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            created_at=user.created_at,
            updated_at=user.updated_at,
            organizations=user_orgs
        )
        
        return {
            "user": user_response,
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60
        }
    
    async def sign_in(self, email: str, password: str, ip_address: Optional[str] = None, user_agent: Optional[str] = None) -> Dict[str, Any]:
        """Sign in with email and password."""
        user = None
        try:
            # First check if user exists and account is locked
            user = await self.user_repo.get_by_email(email)
            if user:
                lockout_info = await self.security_service.check_account_lockout(user.id)
                if lockout_info and lockout_info["locked"]:
                    raise ValueError(f"Account is locked until {lockout_info['locked_until'].strftime('%Y-%m-%d %H:%M:%S UTC')}")
            
            # Authenticate with Supabase Auth
            supabase_auth_result = await self.supabase_auth.sign_in_with_email(email, password)
            
            # Get user from our database by Supabase user ID
            user = await self.user_repo.get_by_email(supabase_auth_result["email"])
            if not user:
                user = await self.user_repo.get_by_firebase_uid(supabase_auth_result["user_id"])
            
            if not user:
                # User exists in Supabase but not in our database (migration case)
                # Create user record in our database
                user_data = {
                    "firebase_uid": supabase_auth_result["user_id"],
                    "email": email.lower(),
                    "display_name": None,  # Will be updated from profile
                    "photo_url": None,
                    "timezone": "America/New_York"
                }
                user = await self.user_repo.create_user(user_data)
                
                # Create default organization for migrated user
                await self._create_default_organization(user.id, user.display_name, user.email)
            
            # Generate our own access token for API access
            access_token = self._create_access_token({"sub": str(user.id), "supabase_id": supabase_auth_result["user_id"]})
            
            # Create session
            session_info = await self.security_service.create_session(
                user_id=user.id,
                token=access_token,
                ip_address=ip_address,
                user_agent=user_agent
            )
            
            # Record successful login attempt
            await self.security_service.record_login_attempt(
                email=email,
                success=True,
                ip_address=ip_address,
                user_agent=user_agent
            )
            
            # Get user organizations
            user_orgs = await self.member_repo.get_user_memberships(user.id)
            
            user_response = UserResponse(
                id=user.id,
                email=user.email,
                display_name=user.display_name,
                photo_url=user.photo_url,
                timezone=user.timezone,
                created_at=user.created_at,
                updated_at=user.updated_at,
                organizations=user_orgs
            )
            
            return {
                "user": user_response,
                "access_token": access_token,
                "token_type": "bearer",
                "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
                "session_id": session_info["session_id"],
                "session_expires_at": session_info["expires_at"]
            }
        except Exception as e:
            message = str(e)

            # Rollback the transaction before attempting to record login attempt
            await self.session.rollback()

            # Record failed login attempt
            failure_reason = "invalid_password"
            if "Invalid" in message or "credentials" in message:
                failure_reason = "invalid_credentials"
            elif "locked" in message.lower():
                failure_reason = "account_locked"
            elif not user:
                failure_reason = "invalid_email"

            try:
                attempt_result = await self.security_service.record_login_attempt(
                    email=email,
                    success=False,
                    ip_address=ip_address,
                    user_agent=user_agent,
                    failure_reason=failure_reason
                )

                if attempt_result["account_locked"]:
                    raise ValueError(f"Account locked due to too many failed attempts. Locked until {attempt_result['lockout_until'].strftime('%Y-%m-%d %H:%M:%S UTC')}")
            except Exception as record_error:
                # If recording fails, log but don't prevent the error response
                print(f"Failed to record login attempt: {record_error}")

            if "Invalid" in message or "credentials" in message:
                raise ValueError("Invalid email or password")
            raise e
            
    
    async def sign_in_with_google(
        self,
        google_token: str,
        invitation_token: Optional[str] = None,
        context: str = "login",
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        """Sign in with Google OAuth."""
        # Authenticate with Supabase Auth using Google token
        supabase_auth_result = await self.supabase_auth.sign_in_with_google(google_token)
        
        email = supabase_auth_result.get("email")
        display_name = supabase_auth_result.get("display_name")
        photo_url = supabase_auth_result.get("photo_url")
        is_new_user = supabase_auth_result.get("is_new_user", False)

        user_response = await self._resolve_google_user(
            supabase_auth_result.get("user_id"),
            email,
            display_name,
            photo_url,
            invitation_token,
            context,
            is_new_user
        )

        return await self._build_auth_response(
            user_response,
            supabase_auth_result.get("user_id"),
            ip_address=ip_address,
            user_agent=user_agent
        )
    
    async def get_google_oauth_url(self, redirect_uri: str, invitation_token: Optional[str] = None, context: str = "login") -> str:
        """Generate Google OAuth URL using Google API Python client."""
        if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
            raise ValueError("Google OAuth not configured")
        
        # Build state parameter with invitation token and context
        state_data = {"context": context}
        if invitation_token:
            state_data["invitation_token"] = invitation_token
        
        state = base64.urlsafe_b64encode(json.dumps(state_data).encode()).decode()
        
        # Create OAuth flow using Google API client
        def create_flow():
            client_config = {
                "web": {
                    "client_id": GOOGLE_CLIENT_ID,
                    "client_secret": GOOGLE_CLIENT_SECRET,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token"
                }
            }
            
            flow = Flow.from_client_config(
                client_config,
                scopes=["openid", "https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/userinfo.profile"],
                state=state,
                # google-auth-oauthlib>=1.2 defaults to auto PKCE. This backend flow
                # is server-side/confidential and recreates Flow on callback, so
                # there is no persisted verifier to reuse. Keep PKCE disabled here.
                autogenerate_code_verifier=False,
            )
            flow.redirect_uri = redirect_uri
            return flow
        
        # Run in thread pool since Flow is synchronous
        loop = asyncio.get_event_loop()
        flow = await loop.run_in_executor(None, create_flow)
        
        # Generate authorization URL
        def get_auth_url():
            auth_url, _ = flow.authorization_url(
                access_type='offline',
                prompt='select_account'
            )
            return auth_url
        
        return await loop.run_in_executor(None, get_auth_url)
    
    async def handle_google_oauth_callback(
        self,
        code: str,
        redirect_uri: str,
        state: Optional[str] = None,
        context: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        """Handle Google OAuth callback using Google API Python client."""
        if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
            raise ValueError("Google OAuth not configured")
        
        # Parse state parameter
        invitation_token = None
        context_value = context or "login"
        if state:
            try:
                state_data = json.loads(base64.urlsafe_b64decode(state).decode())
                invitation_token = state_data.get("invitation_token")
                context_value = state_data.get("context", context_value)
            except Exception:
                pass  # Ignore state parsing errors
        
        # Create OAuth flow and exchange code for tokens using Google API client
        def exchange_code():
            client_config = {
                "web": {
                    "client_id": GOOGLE_CLIENT_ID,
                    "client_secret": GOOGLE_CLIENT_SECRET,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token"
                }
            }
            
            flow = Flow.from_client_config(
                client_config,
                scopes=["openid", "https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/userinfo.profile"],
                state=state,
                # Must match URL-generation flow settings (PKCE disabled).
                autogenerate_code_verifier=False,
            )
            flow.redirect_uri = redirect_uri
            
            # Exchange code for tokens
            try:
                flow.fetch_token(code=code)
            except Exception as exc:
                error_message = getattr(exc, "description", None) or str(exc)
                raise ValueError(f"Google OAuth code exchange failed: {error_message}") from exc
            
            return flow.credentials
        
        # Run in thread pool since Flow is synchronous
        loop = asyncio.get_event_loop()
        credentials = await loop.run_in_executor(None, exchange_code)
        
        if not credentials.id_token:
            raise ValueError("No ID token received from Google")

        supabase_auth_result = await self.supabase_auth.sign_in_with_google(credentials.id_token)

        user_response = await self._resolve_google_user(
            supabase_auth_result.get("user_id"),
            supabase_auth_result.get("email"),
            supabase_auth_result.get("display_name"),
            supabase_auth_result.get("photo_url"),
            invitation_token,
            context_value,
            supabase_auth_result.get("is_new_user", False)
        )

        return await self._build_auth_response(
            user_response,
            supabase_auth_result.get("user_id"),
            ip_address=ip_address,
            user_agent=user_agent
        )
    
    async def verify_google_id_token(self, token: str) -> Dict[str, Any]:
        """Verify Google ID token using Google API Python client."""
        if not GOOGLE_CLIENT_ID:
            raise ValueError("Google Client ID not configured")
        
        def verify_token():
            try:
                # Verify ID token using Google API client
                idinfo = id_token.verify_oauth2_token(
                    token, 
                    Request(), 
                    GOOGLE_CLIENT_ID
                )
                
                return {
                    "user_id": idinfo.get("sub"),
                    "email": idinfo.get("email"),
                    "display_name": idinfo.get("name"),
                    "photo_url": idinfo.get("picture"),
                    "email_verified": idinfo.get("email_verified", False)
                }
            except ValueError as e:
                raise ValueError(f"Invalid ID token: {str(e)}")
            except Exception as e:
                raise ValueError(f"Unexpected error during token verification: {str(e)}")
        
        # Run in thread pool since verification is synchronous
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, verify_token)
    
    async def get_current_user(self, token: str) -> Optional[UserResponse]:
        """Get current user from access token."""
        if _is_demo_auth_token(token):
            return await self._get_demo_user()

        payload = self._verify_access_token(token)
        if not payload:
            return None
        
        user_id = payload.get("sub")
        if not user_id:
            return None
        
        # Retry once on transient pooler-killed-socket disconnects so the
        # user-visible login / auth check doesn't 500 when Supavisor briefly
        # saturates or restarts. See _retry_once_on_disconnect above.
        user = await _retry_once_on_disconnect(
            self.session, lambda: self.user_repo.get_by_id(user_id)
        )
        if not user:
            return None

        user_orgs = await _retry_once_on_disconnect(
            self.session, lambda: self.member_repo.get_user_memberships(user.id)
        )
        
        return UserResponse(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            created_at=user.created_at,
            updated_at=user.updated_at,
            organizations=user_orgs
        )

    async def _get_demo_user(self) -> UserResponse:
        demo_email = os.getenv("DEMO_AUTH_EMAIL", "demo@hihobbes.com")
        demo_org_id = os.getenv("DEMO_AUTH_ORGANIZATION_ID", "e8520687-c73b-4331-a6c1-e2fc534cdc20")
        user = await _retry_once_on_disconnect(
            self.session, lambda: self.user_repo.get_by_email(demo_email)
        )
        if user:
            user_orgs = await _retry_once_on_disconnect(
                self.session, lambda: self.member_repo.get_user_memberships(user.id)
            )
            return UserResponse(
                id=user.id,
                email=user.email,
                display_name=user.display_name or "Hobbes Demo",
                photo_url=user.photo_url,
                timezone=user.timezone,
                created_at=user.created_at,
                updated_at=user.updated_at,
                organizations=user_orgs,
            )

        now = datetime.now(timezone.utc)
        return UserResponse(
            id=UUID("00000000-0000-0000-0000-000000000001"),
            email=demo_email,
            display_name="Hobbes Demo",
            photo_url=None,
            timezone="America/Los_Angeles",
            created_at=now,
            updated_at=now,
            organizations=[
                {
                    "organization_id": demo_org_id,
                    "organization_name": "Hobbes Demo Organization",
                    "role": "admin",
                }
            ],
        )
    
    async def refresh_user_data(self, user_id: UUID) -> Optional[UserResponse]:
        """Refresh user data."""
        return await self.get_user_by_id(user_id)
    
    async def get_user_by_id(self, user_id: UUID) -> Optional[UserResponse]:
        """Get user by ID."""
        user = await self.user_repo.get_by_id(str(user_id))
        if not user:
            return None
        
        user_orgs = await self.member_repo.get_user_memberships(user.id)
        
        return UserResponse(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            photo_url=user.photo_url,
            timezone=user.timezone,
            created_at=user.created_at,
            updated_at=user.updated_at,
            organizations=user_orgs
        )
    
    async def delete_user_account(self, user_id: UUID) -> bool:
        """Delete user account and all related data."""
        # TODO: Implement cascading deletion
        # - Remove from all organizations
        # - Delete created organizations (if sole admin)
        # - Delete user data
        
        # For now, just delete the user record
        return await self.user_repo.delete(str(user_id))
    
    # Session management methods
    async def logout(self, token: str) -> bool:
        """Logout user by revoking session."""
        return await self.security_service.revoke_session(token)
    
    async def logout_all_sessions(self, user_id: UUID) -> int:
        """Logout user from all sessions."""
        return await self.security_service.revoke_all_user_sessions(user_id)
    
    async def get_user_sessions(self, user_id: UUID) -> List[Dict[str, Any]]:
        """Get active sessions for a user."""
        return await self.security_service.get_user_sessions(user_id)
    
    async def validate_session_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Validate session token."""
        if _is_demo_auth_token(token):
            return {"session_id": "demo", "user_id": "demo", "demo": True}
        return await self.security_service.validate_session(token)
    
    async def unlock_user_account(self, user_id: UUID) -> bool:
        """Unlock a user account (admin action)."""
        return await self.security_service.unlock_account(user_id)
    
    async def get_user_login_attempts(self, user_id: UUID, limit: int = 50) -> List[Dict[str, Any]]:
        """Get login attempts for a user."""
        return await self.security_service.get_login_attempts(user_id, limit)
    
    async def get_user_lockout_history(self, user_id: UUID, limit: int = 10) -> List[Dict[str, Any]]:
        """Get lockout history for a user."""
        return await self.security_service.get_lockout_history(user_id, limit)
    
    async def create_extension_auth_token(self, user_id: UUID, org_id: UUID) -> Dict[str, Any]:
        """Create extension auth token."""
        token_data = await self.extension_token_repo.create_token(user_id, org_id)
        return {
            "token_id": token_data["token_id"],
            "expires_at": token_data["expires_at"]
        }
    
    async def consume_extension_auth_token(self, token_id: UUID) -> Optional[Dict[str, Any]]:
        """Consume extension auth token."""
        return await self.extension_token_repo.consume_token(token_id)


class OrganizationService:
    """Service for organization operations."""
    
    def __init__(self, session: AsyncSession):
        self.session = session
        self.org_repo = OrganizationRepository(session)
        self.member_repo = OrganizationMemberRepository(session)
        self.invitation_repo = OrganizationInvitationRepository(session)
    
    async def create_organization(self, name: str, created_by: UUID, company_url: Optional[str] = None) -> OrganizationResponse:
        """Create a new organization."""
        org_data = {
            "name": name,
            "created_by_user_id": created_by
        }
        
        org = await self.org_repo.create_organization(org_data)
        
        # Add creator as admin
        await self.member_repo.add_member(org.id, created_by, "admin")
        
        # TODO: Generate company context if URL provided (integrate with existing scraper)
        
        return OrganizationResponse(
            id=org.id,
            legacy_firestore_id=org.legacy_firestore_id,
            name=org.name,
            created_by_user_id=org.created_by_user_id,
            created_at=org.created_at,
            updated_at=org.updated_at,
            member_count=1
        )
    
    async def get_organization(self, org_id: UUID) -> Optional[OrganizationResponse]:
        """Get organization by ID."""
        org = await self.org_repo.get_by_id(str(org_id))
        if not org:
            return None
        
        member_count = await self.org_repo.get_organization_member_count(org.id)
        
        return OrganizationResponse(
            id=org.id,
            legacy_firestore_id=org.legacy_firestore_id,
            name=org.name,
            created_by_user_id=org.created_by_user_id,
            created_at=org.created_at,
            updated_at=org.updated_at,
            member_count=member_count
        )
    
    async def get_user_organizations(self, user_id: UUID) -> List[OrganizationResponse]:
        """Get all organizations for a user."""
        orgs = await self.org_repo.get_user_organizations(user_id)
        
        org_responses = []
        for org in orgs:
            member_count = await self.org_repo.get_organization_member_count(org.id)
            org_responses.append(OrganizationResponse(
                id=org.id,
                legacy_firestore_id=org.legacy_firestore_id,
                name=org.name,
                created_by_user_id=org.created_by_user_id,
                created_at=org.created_at,
                updated_at=org.updated_at,
                member_count=member_count
            ))
        
        return org_responses
    
    async def update_organization(self, org_id: UUID, updates: Dict[str, Any]) -> Optional[OrganizationResponse]:
        """Update organization."""
        updated_org = await self.org_repo.update(str(org_id), updates)
        if not updated_org:
            return None
        
        member_count = await self.org_repo.get_organization_member_count(org_id)
        
        return OrganizationResponse(
            id=updated_org.id,
            legacy_firestore_id=updated_org.legacy_firestore_id,
            name=updated_org.name,
            created_by_user_id=updated_org.created_by_user_id,
            created_at=updated_org.created_at,
            updated_at=updated_org.updated_at,
            member_count=member_count
        )
    
    async def delete_organization(self, org_id: UUID) -> bool:
        """Delete organization with cascading cleanup."""
        # TODO: Implement cascading deletion
        # - Delete all agents
        # - Delete all knowledge sources
        # - Delete all session recordings
        # - Delete all invitations
        # - Delete all memberships
        # - Delete organization
        
        return await self.org_repo.delete(str(org_id))
    
    # Member management
    async def get_organization_members(self, org_id: UUID) -> List[OrganizationMemberResponse]:
        """Get organization members."""
        members_data = await self.member_repo.get_organization_members(org_id)
        
        return [
            OrganizationMemberResponse(**member_data)
            for member_data in members_data
        ]
    
    async def add_organization_member(self, org_id: UUID, user_id: UUID, role: str) -> OrganizationMemberResponse:
        """Add member to organization."""
        member = await self.member_repo.add_member(org_id, user_id, role)
        
        # Get member with user details
        members_data = await self.member_repo.get_organization_members(org_id)
        member_data = next((m for m in members_data if m["user_id"] == str(user_id)), None)
        
        if member_data:
            return OrganizationMemberResponse(**member_data)
        
        return OrganizationMemberResponse(
            id=member.id,
            organization_id=member.organization_id,
            user_id=member.user_id,
            role=member.role,
            joined_at=member.joined_at,
            created_at=member.created_at
        )
    
    async def remove_organization_member(self, org_id: UUID, user_id: UUID) -> bool:
        """Remove member from organization."""
        # Check if user is admin and if they're the last admin
        user_role = await self.org_repo.get_user_role_in_organization(user_id, org_id)
        if user_role == "admin":
            admin_count = await self.member_repo.count_admins_in_organization(org_id)
            if admin_count <= 1:
                raise ValueError("Cannot remove the last admin from the organization")
        
        return await self.member_repo.remove_member(user_id, org_id)
    
    # Invitation management
    async def create_invitation(self, org_id: UUID, email: str, role: str, invited_by: UUID) -> OrganizationInvitationResponse:
        """Create organization invitation."""
        invitation = await self.invitation_repo.create_invitation(org_id, email, role, invited_by)
        
        # Get invitation with organization details
        invitations_data = await self.invitation_repo.get_organization_invitations(org_id)
        invitation_data = next((i for i in invitations_data if i["id"] == str(invitation.id)), None)
        
        if invitation_data:
            return OrganizationInvitationResponse(**invitation_data)
        
        return OrganizationInvitationResponse(
            id=invitation.id,
            organization_id=invitation.organization_id,
            email=invitation.email,
            role=invitation.role,
            status=invitation.status,
            invited_by=invitation.invited_by,
            token=invitation.token,
            invited_at=invitation.invited_at,
            expires_at=invitation.expires_at,
            accepted_at=invitation.accepted_at,
            created_at=invitation.created_at
        )
    
    async def get_organization_invitations(self, org_id: UUID) -> List[OrganizationInvitationResponse]:
        """Get organization invitations."""
        invitations_data = await self.invitation_repo.get_organization_invitations(org_id)
        
        return [
            OrganizationInvitationResponse(**invitation_data)
            for invitation_data in invitations_data
        ]
    
    async def accept_invitation_by_token(self, token: str, user_id: UUID, user_email: str) -> OrganizationInvitationResponse:
        """Accept invitation by token."""
        invitation = await self.invitation_repo.get_invitation_by_token(token)
        
        if not invitation:
            raise ValueError("Invalid or expired invitation link")
        
        if invitation.email != user_email.lower():
            raise ValueError("This invitation was sent to a different email address")
        
        # Check if user is already a member
        is_member = await self.org_repo.user_is_organization_member(user_id, invitation.organization_id)
        
        if not is_member:
            # Add user to organization
            await self.member_repo.add_member(invitation.organization_id, user_id, invitation.role)
        
        # Accept invitation
        accepted_invitation = await self.invitation_repo.accept_invitation(invitation.id)
        
        if accepted_invitation:
            return OrganizationInvitationResponse(
                id=accepted_invitation.id,
                organization_id=accepted_invitation.organization_id,
                email=accepted_invitation.email,
                role=accepted_invitation.role,
                status=accepted_invitation.status,
                invited_by=accepted_invitation.invited_by,
                token=accepted_invitation.token,
                invited_at=accepted_invitation.invited_at,
                expires_at=accepted_invitation.expires_at,
                accepted_at=accepted_invitation.accepted_at,
                created_at=accepted_invitation.created_at
            )
        
        raise ValueError("Failed to accept invitation")
    
    async def validate_invitation_token(self, token: str) -> InvitationValidation:
        """Validate invitation token."""
        validation_data = await self.invitation_repo.validate_invitation_token(token)
        
        invitation_response = None
        if validation_data["valid"] and validation_data["invitation"]:
            invitation_response = OrganizationInvitationResponse(**validation_data["invitation"])
        
        return InvitationValidation(
            valid=validation_data["valid"],
            invitation=invitation_response
        )
    
    async def revoke_invitation(self, org_id: UUID, email: str) -> bool:
        """Revoke invitation by email."""
        return await self.invitation_repo.revoke_invitation_by_email(org_id, email)
    
    async def get_pending_invitation_by_email(self, email: str) -> Optional[OrganizationInvitationResponse]:
        """Get pending invitation by email."""
        invitation = await self.invitation_repo.get_pending_invitation_by_email(email)
        
        if invitation:
            return OrganizationInvitationResponse(
                id=invitation.id,
                organization_id=invitation.organization_id,
                email=invitation.email,
                role=invitation.role,
                status=invitation.status,
                invited_by=invitation.invited_by,
                token=invitation.token,
                invited_at=invitation.invited_at,
                expires_at=invitation.expires_at,
                accepted_at=invitation.accepted_at,
                created_at=invitation.created_at
            )
        
        return None
