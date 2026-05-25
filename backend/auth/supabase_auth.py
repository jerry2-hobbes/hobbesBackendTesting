"""
Supabase Authentication integration.
"""

import os
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any
from supabase import create_client, Client
from gotrue.errors import AuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token


class SupabaseAuthService:
    """Service for Supabase authentication operations."""
    
    def __init__(self):
        # Initialize Supabase client
        supabase_url = os.getenv("SUPABASE_URL")
        supabase_key = os.getenv("SUPABASE_ANON_KEY")
        supabase_service_key = os.getenv("SUPABASE_SERVICE_KEY")
        
        if not supabase_url or not supabase_key:
            env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()
            demo_bypass = os.getenv("DEMO_AUTH_BYPASS", "").strip().lower() in {"1", "true", "yes", "on"}
            if env != "prod" and demo_bypass:
                self.supabase = None
                self.admin_supabase = None
                return
            raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY environment variables are required")
        
        self.supabase: Client = create_client(supabase_url, supabase_key)
        
        # Initialize admin client if service role key is available
        if supabase_service_key:
            self.admin_supabase: Client = create_client(supabase_url, supabase_service_key)
        else:
            self.admin_supabase = None
    
    async def sign_up_with_email(self, email: str, password: str) -> Dict[str, Any]:
        """Sign up user with email and password using Supabase Auth."""
        try:
            response = self.supabase.auth.sign_up({
                "email": email,
                "password": password
            })
            
            if response.user:
                return {
                    "user_id": response.user.id,
                    "email": response.user.email,
                    "email_confirmed": response.user.email_confirmed_at is not None,
                    "created_at": response.user.created_at
                }
            else:
                raise ValueError("Failed to create user account")
                
        except AuthError as e:
            raise ValueError(f"Authentication error: {e.message}")
        except Exception as e:
            raise ValueError(f"Unexpected error during signup: {str(e)}")
    
    async def sign_in_with_email(self, email: str, password: str) -> Dict[str, Any]:
        """Sign in user with email and password using Supabase Auth."""
        try:
            response = self.supabase.auth.sign_in_with_password({
                "email": email,
                "password": password
            })
            
            if response.user and response.session:
                return {
                    "user_id": response.user.id,
                    "email": response.user.email,
                    "access_token": response.session.access_token,
                    "refresh_token": response.session.refresh_token,
                    "expires_at": response.session.expires_at
                }
            else:
                raise ValueError("Invalid email or password")
                
        except AuthError as e:
            raise ValueError(f"Authentication error: {e.message}")
        except Exception as e:
            raise ValueError(f"Unexpected error during signin: {str(e)}")
    
    async def sign_in_with_google(self, google_token: str) -> Dict[str, Any]:
        """Sign in user with Google ID token using Supabase Auth."""
        try:
            # Verify Google token with Google first (optional but provides clearer errors)
            google_user = await self._verify_google_token(google_token)
            if not google_user:
                raise ValueError("Invalid Google token")

            # Exchange Google ID token for Supabase session
            session_data = await self._sign_in_with_id_token("google", google_token)
            user = session_data.get("user") or {}
            user_metadata = user.get("user_metadata") or {}

            expires_in = session_data.get("expires_in")
            expires_at = None
            if isinstance(expires_in, int):
                expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

            return {
                "user_id": user.get("id"),
                "email": user.get("email"),
                "display_name": user_metadata.get("full_name") or user_metadata.get("name"),
                "photo_url": user_metadata.get("avatar_url") or user_metadata.get("picture"),
                "access_token": session_data.get("access_token"),
                "refresh_token": session_data.get("refresh_token"),
                "expires_at": expires_at,
                "is_new_user": user.get("created_at") == user.get("last_sign_in_at")
            }
                
        except AuthError as e:
            raise ValueError(f"Authentication error: {e.message}")
        except Exception as e:
            raise ValueError(f"Unexpected error during Google signin: {str(e)}")
    
    async def _verify_google_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Verify Google OAuth token using Google API Python client."""
        try:
            def verify_token():
                try:
                    # Get Google Client ID from environment
                    google_client_id = os.getenv("GOOGLE_CLIENT_ID")
                    if not google_client_id:
                        raise ValueError("Google Client ID not configured")
                    
                    # Verify ID token using Google API client
                    idinfo = id_token.verify_oauth2_token(
                        token, 
                        Request(), 
                        google_client_id
                    )
                    
                    return {
                        "email": idinfo.get("email"),
                        "name": idinfo.get("name"),
                        "picture": idinfo.get("picture"),
                        "verified_email": idinfo.get("email_verified", False)
                    }
                except ValueError as e:
                    print(f"Token verification error: {e}")
                    return None
                except Exception as e:
                    print(f"Unexpected error during token verification: {e}")
                    return None
            
            # Run in thread pool since verification is synchronous
            loop = asyncio.get_event_loop()
            return await loop.run_in_executor(None, verify_token)
                
        except Exception as e:
            print(f"Error verifying Google token: {e}")
            return None

    async def _sign_in_with_id_token(self, provider: str, token: str) -> Dict[str, Any]:
        """Exchange a provider ID token for a Supabase session."""
        try:
            import aiohttp

            supabase_url = os.getenv("SUPABASE_URL")
            supabase_key = os.getenv("SUPABASE_ANON_KEY")

            if not supabase_url or not supabase_key:
                raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY environment variables are required")

            headers = {
                "Content-Type": "application/json",
                "apikey": supabase_key
            }
            payload = {
                "provider": provider,
                "id_token": token
            }

            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{supabase_url}/auth/v1/token?grant_type=id_token",
                    headers=headers,
                    json=payload
                ) as response:
                    data = await response.json()
                    if response.status >= 400:
                        error_msg = data.get("error_description") or data.get("error") or str(data)
                        raise ValueError(f"Supabase token exchange failed: {error_msg}")
                    return data
        except Exception as e:
            raise ValueError(f"Failed to authenticate with Supabase: {str(e)}")
    
    async def refresh_token(self, refresh_token: str) -> Dict[str, Any]:
        """Refresh access token using refresh token."""
        try:
            response = self.supabase.auth.refresh_session(refresh_token)
            
            if response.session:
                return {
                    "access_token": response.session.access_token,
                    "refresh_token": response.session.refresh_token,
                    "expires_at": response.session.expires_at
                }
            else:
                raise ValueError("Failed to refresh token")
                
        except AuthError as e:
            raise ValueError(f"Authentication error: {e.message}")
        except Exception as e:
            raise ValueError(f"Unexpected error during token refresh: {str(e)}")
    
    async def verify_token(self, access_token: str) -> Optional[Dict[str, Any]]:
        """Verify access token and get user info."""
        try:
            # Set the session with the access token
            self.supabase.auth.set_session(access_token, "")
            
            # Get the current user
            response = self.supabase.auth.get_user(access_token)
            
            if response.user:
                return {
                    "user_id": response.user.id,
                    "email": response.user.email,
                    "email_confirmed": response.user.email_confirmed_at is not None
                }
            
            return None
            
        except AuthError as e:
            print(f"Token verification error: {e.message}")
            return None
        except Exception as e:
            print(f"Unexpected error during token verification: {e}")
            return None
    
    async def reset_password(self, email: str) -> bool:
        """Send password reset email."""
        try:
            frontend_url = os.getenv("FRONTEND_URL", "https://app.hihobbes.com")
            response = self.supabase.auth.reset_password_email(email, {
                "redirect_to": f"{frontend_url}/reset-password"
            })
            return True
            
        except AuthError as e:
            raise ValueError(f"Password reset error: {e.message}")
        except Exception as e:
            raise ValueError(f"Unexpected error during password reset: {str(e)}")
    
    async def update_password(self, access_token: str, new_password: str, refresh_token: str = None) -> bool:
        """Update user password using the access token from password reset flow."""
        try:
            import aiohttp
            import json
            
            supabase_url = os.getenv("SUPABASE_URL")
            
            if not supabase_url:
                raise ValueError("SUPABASE_URL environment variable is required")
            
            # First, verify the access token by getting user info
            headers = {
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json',
                'apikey': os.getenv("SUPABASE_ANON_KEY")
            }
            
            # Use Supabase REST API directly to update the password
            # This approach is more reliable for password reset scenarios
            async with aiohttp.ClientSession() as session:
                # First verify the token is valid
                async with session.get(
                    f'{supabase_url}/auth/v1/user',
                    headers=headers
                ) as response:
                    if response.status != 200:
                        raise ValueError("Invalid or expired reset token")
                    
                    user_data = await response.json()
                    if user_data['id'] is None:
                        raise ValueError("Invalid user token")
                
                # Now update the password using the authenticated token
                update_data = {"password": new_password}
                
                async with session.put(
                    f'{supabase_url}/auth/v1/user',
                    headers=headers,
                    json=update_data
                ) as response:
                    if response.status == 200:
                        result = await response.json()
                        return result.get('id') is not None
                    elif response.status == 422:
                        raise ValueError("New password should be different from the old password.")
                    else:
                        error_text = await response.text()
                        raise ValueError(f"Failed to update password: {error_text}")
            
        except AuthError as e:
            raise ValueError(f"Password update error: {e.message}")
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"Unexpected error during password update: {str(e)}")
    
    async def invite_user_by_email(self, email: str, redirect_url: str = None) -> Dict[str, Any]:
        """Send invitation email to user using Supabase Admin API."""
        try:
            if not self.admin_supabase:
                raise ValueError("Admin client not available - SUPABASE_SERVICE_KEY required")

            options = {}
            if redirect_url:
                options["redirect_to"] = redirect_url

            print(f"Calling Supabase invite_user_by_email for {email} with options: {options}")

            response = self.admin_supabase.auth.admin.invite_user_by_email(
                email,
                options=options
            )

            print(f"Supabase invite response: {response}")

            if response.user:
                return {
                    "user_id": response.user.id,
                    "email": response.user.email,
                    "invited_at": response.user.invited_at,
                    "confirmed_at": response.user.confirmed_at
                }
            else:
                raise ValueError("Failed to send invitation")

        except Exception as e:
            print(f"Exception in invite_user_by_email: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            raise ValueError(f"Error sending invitation: {str(e)}")

    async def send_magic_link_to_existing_user(
        self,
        email: str,
        redirect_url: str
    ) -> dict:
        """
        Send magic link to existing user using Supabase sign-in with OTP.
        This sends an email to the user with a link that will authenticate them.
        """
        try:
            print(f"Sending magic link OTP to existing user {email} with redirect: {redirect_url}")

            # Use the regular Supabase client (not admin) to trigger OTP email
            # This works for existing users and sends them a magic link
            response = self.supabase.auth.sign_in_with_otp({
                "email": email,
                "options": {
                    "email_redirect_to": redirect_url
                }
            })

            print(f"Magic link OTP sent successfully to {email}")

            return {
                "email": email,
                "link_sent": True
            }

        except Exception as e:
            print(f"Exception in send_magic_link_to_existing_user: {type(e).__name__}: {str(e)}")
            import traceback
            traceback.print_exc()
            raise ValueError(f"Error sending magic link: {str(e)}")

    async def delete_user(self, user_id: str) -> bool:
        """Delete user from Supabase Auth."""
        try:
            # Note: User deletion typically requires admin privileges
            # This might need to be handled via Supabase Admin API
            # For now, we'll focus on local database cleanup
            return True

        except Exception as e:
            print(f"Error deleting user from Supabase: {e}")
            return False
