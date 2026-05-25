"""
Supabase utilities for Lambda handlers.
Lightweight implementation without external dependencies that could interfere with lambda packages.
"""

import json
import os
import boto3
import asyncio
import aiohttp
from urllib.parse import quote
from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta, timezone

class SupabaseLambdaClient:
    """
    Lightweight Supabase client for Lambda functions.
    Uses direct REST API calls to avoid heavy dependencies.
    """
    
    def __init__(self):
        """Initialize Supabase client with environment variables"""
        self.supabase_url = os.getenv('SUPABASE_URL')
        self.supabase_anon_key = os.getenv('SUPABASE_ANON_KEY')
        self.access_token = os.getenv('SUPABASE_ANON_KEY')
        self.supabase_service_role_key = None  # Will be loaded from SSM if needed
        
        if not self.supabase_url or not self.supabase_anon_key:
            raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY environment variables are required")
        
    def _get_service_role_key(self) -> str:
        """Get Supabase service role key from SSM (cached)"""
        if self.supabase_service_role_key:
            return self.supabase_service_role_key
            
        try:
            ssm = boto3.client('ssm', region_name='us-west-2')
            param_name = os.environ.get('SUPABASE_SERVICE_ROLE_KEY_PARAM', '/supabase/service-role-key')
            
            print(f"Retrieving Supabase service role key from: {param_name}")
            response = ssm.get_parameter(Name=param_name, WithDecryption=True)
            self.supabase_service_role_key = response['Parameter']['Value']
            
            return self.supabase_service_role_key
        except Exception as e:
            print(f"Error retrieving Supabase service role key: {str(e)}")
            raise
    
    def _get_headers(self, use_service_role: bool = False, access_token: str = None) -> Dict[str, str]:
        """Get headers for Supabase API calls"""
        if access_token:
            # Use user access token (for authenticated requests)
            return {
                'Authorization': f'Bearer {access_token}',
                'apikey': self.supabase_anon_key,
                'Content-Type': 'application/json',
                'Prefer': 'count=exact'
            }
        elif use_service_role:
            # Use service role key (for admin operations)
            service_key = self._get_service_role_key()
            return {
                'Authorization': f'Bearer {service_key}',
                'apikey': service_key,
                'Content-Type': 'application/json',
                'Prefer': 'count=exact'
            }
        else:
            # Use anon key (for public operations)
            return {
                'Authorization': f'Bearer {self.supabase_anon_key}',
                'apikey': self.supabase_anon_key,
                'Content-Type': 'application/json',
                'Prefer': 'count=exact'
            }
    
    async def get_organization(self, org_id: str) -> Optional[Dict[str, Any]]:
        """Get organization by ID"""
        try:
            url = f"{self.supabase_url}/rest/v1/organizations?id=eq.{org_id}&select=*"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    if response.status == 200:
                        data = await response.json()
                        return data[0] if data else None
                    else:
                        print(f"Error fetching organization: {response.status} - {await response.text()}")
                        return None
        except Exception as e:
            print(f"Error in get_organization: {str(e)}")
            return None
    
    async def list_organizations(self) -> List[Dict[str, Any]]:
        """List all organizations"""
        try:
            url = f"{self.supabase_url}/rest/v1/organizations?select=*"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    if response.status == 200:
                        return await response.json()
                    else:
                        print(f"Error listing organizations: {response.status} - {await response.text()}")
                        return []
        except Exception as e:
            print(f"Error in list_organizations: {str(e)}")
            return []
    
    async def update_organization(self, org_id: str, data: Dict[str, Any]) -> bool:
        """Update organization"""
        try:
            url = f"{self.supabase_url}/rest/v1/organizations?id=eq.{org_id}"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.patch(url, json=data, headers=headers) as response:
                    return response.status in [200, 204]
        except Exception as e:
            print(f"Error in update_organization: {str(e)}")
            return False
    
    async def get_agent_config(self, organization_id: str, display_id: str = None) -> Optional[Dict[str, Any]]:
        """Get agent configuration"""
        try:
            # First get the organization to find the agent
            org = await self.get_organization(organization_id)
            if not org:
                return {"error": "OrganizationNotFound"}
            
            # Get agents for the organization
            agents_url = f"{self.supabase_url}/rest/v1/agents?organization_id=eq.{organization_id}&select=*"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.get(agents_url, headers=headers) as response:
                    if response.status != 200:
                        return {"error": "AgentNotFound"}
                    
                    agents = await response.json()
                    if not agents:
                        return {"error": "AgentNotFound"}
                    
                    # Find agent by display_id if provided, otherwise use first agent
                    agent = None
                    if display_id:
                        for a in agents:
                            # Check if any version has this display_id
                            versions = a.get('versions', {})
                            for version_id, version_data in versions.items():
                                if version_data.get('config', {}).get('displayId') == display_id:
                                    agent = a
                                    break
                            if agent:
                                break
                    
                    if not agent:
                        agent = agents[0]  # Use first agent if no display_id match
                    
                    # Get production version
                    prod_version_id = agent.get('latestProdVersion')
                    if not prod_version_id:
                        return {"error": "ProdVersionMissing"}
                    
                    versions = agent.get('versions', {})
                    if prod_version_id not in versions:
                        return {"error": "ProdVersionDocMissing"}
                    
                    config = versions[prod_version_id].get('config', {})
                    
                    # Check if support email is configured
                    support_email = org.get('supportEmail')
                    if not support_email:
                        return {"error": "SupportEmailMissingInConfig"}
                    
                    return {
                        "supportEmail": support_email,
                        "confirmation_message": config.get('confirmationMessage', 
                            "Your message has been sent. Our team will respond within 48 hours.")
                    }
                    
        except Exception as e:
            print(f"Error in get_agent_config: {str(e)}")
            return {"error": "SupabaseError"}
    
    async def get_walkthrough(self, walkthrough_id: str) -> Optional[Dict[str, Any]]:
        """Get walkthrough by ID (supports both UUID and legacy Firestore ID)"""
        try:
            # First try by UUID
            url = f"{self.supabase_url}/rest/v1/walkthroughs?id=eq.{walkthrough_id}&select=*"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    if response.status == 200:
                        data = await response.json()
                        if data:
                            return data[0]
                    
                    # If not found by UUID, try by legacy Firestore ID
                    legacy_url = f"{self.supabase_url}/rest/v1/walkthroughs?legacy_firestore_id=eq.{walkthrough_id}&select=*"
                    async with session.get(legacy_url, headers=headers) as legacy_response:
                        if legacy_response.status == 200:
                            legacy_data = await legacy_response.json()
                            return legacy_data[0] if legacy_data else None
                        else:
                            print(f"Error fetching walkthrough by legacy ID: {legacy_response.status} - {await legacy_response.text()}")
                            return None
        except Exception as e:
            print(f"Error in get_walkthrough: {str(e)}")
            return None
    
    async def cleanup_expired_sessions(self) -> int:
        """Clean up expired sessions by marking them as inactive"""
        try:
            current_time_obj = datetime.now(timezone.utc)
            current_time = current_time_obj.strftime('%Y-%m-%dT%H:%M:%S+00:00')
            current_time_encoded = quote(current_time)
            
            # Update expired sessions to inactive
            url = f"{self.supabase_url}/rest/v1/user_sessions?expires_at=lt.{current_time_encoded}&is_active=eq.true"
            headers = self._get_headers(access_token=self.access_token)
            
            update_data = {
                "is_active": False,
                "revoked_at": current_time
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.patch(url, json=update_data, headers=headers) as response:
                    if response.status in [200, 204]:
                        # Get count of affected rows from response header or body
                        content_range = response.headers.get('content-range', '')
                        if content_range:
                            # Parse "0-4/5" format to get total count
                            # Handle case where content-range is "0-0/*" (unknown count)
                            if content_range.endswith('/*'):
                                return 0
                            total = content_range.split('/')[-1]
                            return int(total) if total.isdigit() else 0
                        return 0
                    else:
                        print(f"Error cleaning expired sessions: {response.status} - {await response.text()}")
                        return 0
        except Exception as e:
            print(f"Error in cleanup_expired_sessions: {str(e)}")
            raise
    
    async def delete_old_sessions(self, days_old: int = 90) -> int:
        """Delete sessions older than specified days"""
        try:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days_old)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            cutoff_date_encoded = quote(cutoff_date)
            
            url = f"{self.supabase_url}/rest/v1/user_sessions?created_at=lt.{cutoff_date_encoded}"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.delete(url, headers=headers) as response:
                    if response.status in [200, 204]:
                        # Get count from response header
                        content_range = response.headers.get('content-range', '')
                        if content_range:
                            # Handle case where content-range is "0-0/*" (unknown count)
                            if content_range.endswith('/*'):
                                return 0
                            total = content_range.split('/')[-1]
                            return int(total) if total.isdigit() else 0
                        return 0
                    else:
                        print(f"Error deleting old sessions: {response.status} - {await response.text()}")
                        return 0
        except Exception as e:
            print(f"Error in delete_old_sessions: {str(e)}")
            raise
    
    async def cleanup_inactive_sessions(self, inactive_days: int = 30) -> int:
        """Clean up sessions that have been inactive for specified days"""
        try:
            current_time = datetime.now(timezone.utc)
            inactive_cutoff = (current_time - timedelta(days=inactive_days)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            current_time_iso = current_time.strftime('%Y-%m-%dT%H:%M:%S+00:00')
            inactive_cutoff_encoded = quote(inactive_cutoff)
            current_time_encoded = quote(current_time_iso)
            
            # Update inactive sessions that are still active and not expired
            url = f"{self.supabase_url}/rest/v1/user_sessions?last_activity=lt.{inactive_cutoff_encoded}&is_active=eq.true&expires_at=gt.{current_time_encoded}"
            headers = self._get_headers(access_token=self.access_token)
            
            update_data = {
                "is_active": False,
                "revoked_at": current_time_iso
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.patch(url, json=update_data, headers=headers) as response:
                    if response.status in [200, 204]:
                        content_range = response.headers.get('content-range', '')
                        if content_range:
                            # Handle case where content-range is "0-0/*" (unknown count)
                            if content_range.endswith('/*'):
                                return 0
                            total = content_range.split('/')[-1]
                            return int(total) if total.isdigit() else 0
                        return 0
                    else:
                        print(f"Error cleaning inactive sessions: {response.status} - {await response.text()}")
                        return 0
        except Exception as e:
            print(f"Error in cleanup_inactive_sessions: {str(e)}")
            raise
    
    async def get_session_statistics(self) -> Dict[str, int]:
        """Get statistics about user sessions"""
        try:
            current_time = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            inactive_cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            current_time_encoded = quote(current_time)
            inactive_cutoff_encoded = quote(inactive_cutoff)
            
            headers = self._get_headers(access_token=self.access_token)
            stats = {}
            
            async with aiohttp.ClientSession() as session:
                # Total sessions
                url = f"{self.supabase_url}/rest/v1/user_sessions?select=count"
                async with session.head(url, headers=headers) as response:
                    content_range = response.headers.get('content-range', '0-0/0')
                    # Handle case where content-range is "0-0/*" (unknown count)
                    if content_range.endswith('/*'):
                        stats['total_sessions'] = 0
                    else:
                        stats['total_sessions'] = int(content_range.split('/')[-1])
                
                # Active sessions
                url = f"{self.supabase_url}/rest/v1/user_sessions?is_active=eq.true&select=count"
                async with session.head(url, headers=headers) as response:
                    content_range = response.headers.get('content-range', '0-0/0')
                    if content_range.endswith('/*'):
                        stats['active_sessions'] = 0
                    else:
                        stats['active_sessions'] = int(content_range.split('/')[-1])
                
                # Expired sessions
                url = f"{self.supabase_url}/rest/v1/user_sessions?expires_at=lt.{current_time_encoded}&is_active=eq.true&select=count"
                async with session.head(url, headers=headers) as response:
                    content_range = response.headers.get('content-range', '0-0/0')
                    if content_range.endswith('/*'):
                        stats['expired_sessions'] = 0
                    else:
                        stats['expired_sessions'] = int(content_range.split('/')[-1])
                
                # Inactive sessions
                url = f"{self.supabase_url}/rest/v1/user_sessions?last_activity=lt.{inactive_cutoff_encoded}&is_active=eq.true&select=count"
                async with session.head(url, headers=headers) as response:
                    content_range = response.headers.get('content-range', '0-0/0')
                    if content_range.endswith('/*'):
                        stats['inactive_sessions'] = 0
                    else:
                        stats['inactive_sessions'] = int(content_range.split('/')[-1])
            
            print(f"Session statistics: {stats}")
            return stats
        except Exception as e:
            print(f"Error in get_session_statistics: {str(e)}")
            return {}
    
    async def cleanup_old_login_attempts(self, days_old: int = 90) -> int:
        """Clean up old login attempts"""
        try:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days_old)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            cutoff_date_encoded = quote(cutoff_date)
            
            url = f"{self.supabase_url}/rest/v1/login_attempts?attempted_at=lt.{cutoff_date_encoded}"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.delete(url, headers=headers) as response:
                    if response.status in [200, 204]:
                        content_range = response.headers.get('content-range', '')
                        if content_range:
                            # Handle case where content-range is "0-0/*" (unknown count)
                            if content_range.endswith('/*'):
                                return 0
                            total = content_range.split('/')[-1]
                            return int(total) if total.isdigit() else 0
                        return 0
                    else:
                        print(f"Error cleaning old login attempts: {response.status} - {await response.text()}")
                        return 0
        except Exception as e:
            print(f"Error in cleanup_old_login_attempts: {str(e)}")
            raise
    
    async def cleanup_old_lockouts(self, days_old: int = 180) -> int:
        """Clean up old account lockout records"""
        try:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days_old)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
            cutoff_date_encoded = quote(cutoff_date)
            
            url = f"{self.supabase_url}/rest/v1/account_lockouts?locked_at=lt.{cutoff_date_encoded}"
            headers = self._get_headers(access_token=self.access_token)
            
            async with aiohttp.ClientSession() as session:
                async with session.delete(url, headers=headers) as response:
                    if response.status in [200, 204]:
                        content_range = response.headers.get('content-range', '')
                        if content_range:
                            # Handle case where content-range is "0-0/*" (unknown count)
                            if content_range.endswith('/*'):
                                return 0
                            total = content_range.split('/')[-1]
                            return int(total) if total.isdigit() else 0
                        return 0
                    else:
                        print(f"Error cleaning old lockouts: {response.status} - {await response.text()}")
                        return 0
        except Exception as e:
            print(f"Error in cleanup_old_lockouts: {str(e)}")
            raise

# Create a singleton instance for lambda functions
supabase_client = SupabaseLambdaClient()