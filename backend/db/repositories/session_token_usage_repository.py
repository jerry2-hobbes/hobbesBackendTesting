"""
SessionTokenUsage repository with token usage-specific operations.
"""

from typing import Optional, Dict, Any
from datetime import datetime, timezone
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_token_usage import SessionTokenUsage

class SessionTokenUsageRepository(BaseRepository[SessionTokenUsage]):
    """Repository for SessionTokenUsage operations."""
    
    def __init__(self, session):
        super().__init__(session, SessionTokenUsage)
    
    async def get_by_session_id(self, session_id: str) -> Optional[SessionTokenUsage]:
        """Get token usage for a session."""
        return await self.find_one({"session_recording_id": session_id})
    
    async def update_token_usage(self, session_id: str, usage_metadata: Dict[str, Any]) -> SessionTokenUsage:
        """
        Update token usage for a session.
        
        Args:
            session_id: Session recording UUID
            usage_metadata: Dictionary containing token usage data from API
                - totalTokenCount: Total tokens used
                - promptTokenCount: Prompt tokens
                - responseTokenCount: Response tokens
                - cachedContentTokenCount: Cached content tokens
                - toolUsePromptTokenCount: Tool use prompt tokens
                - thoughtsTokenCount: Thoughts tokens
                
        Returns:
            SessionTokenUsage: The updated or created token usage record
        """
        try:
            # Get existing token usage record
            existing_usage = await self.get_by_session_id(session_id)
            
            # Extract token counts from usage metadata (ensure None becomes 0)
            total_tokens = usage_metadata.get("totalTokenCount", 0) or 0
            prompt_tokens = usage_metadata.get("promptTokenCount", 0) or 0
            response_tokens = usage_metadata.get("responseTokenCount", 0) or 0
            cached_tokens = usage_metadata.get("cachedContentTokenCount", 0) or 0
            tool_use_tokens = usage_metadata.get("toolUsePromptTokenCount", 0) or 0
            thoughts_tokens = usage_metadata.get("thoughtsTokenCount", 0) or 0
            
            if existing_usage:
                # Update existing record (cumulative)
                existing_usage.total_tokens = (existing_usage.total_tokens or 0) + total_tokens
                existing_usage.prompt_tokens = (existing_usage.prompt_tokens or 0) + prompt_tokens
                existing_usage.response_tokens = (existing_usage.response_tokens or 0) + response_tokens
                existing_usage.cached_content_tokens = (existing_usage.cached_content_tokens or 0) + cached_tokens
                existing_usage.tool_use_prompt_tokens = (existing_usage.tool_use_prompt_tokens or 0) + tool_use_tokens
                existing_usage.thoughts_tokens = (existing_usage.thoughts_tokens or 0) + thoughts_tokens
                existing_usage.last_updated = datetime.now(timezone.utc)
                
                await self.session.commit()
                await self.session.refresh(existing_usage)
                return existing_usage
            else:
                # Create new record
                token_usage = SessionTokenUsage(
                    session_recording_id=session_id,
                    total_tokens=total_tokens,
                    prompt_tokens=prompt_tokens,
                    response_tokens=response_tokens,
                    cached_content_tokens=cached_tokens,
                    tool_use_prompt_tokens=tool_use_tokens,
                    thoughts_tokens=thoughts_tokens,
                    last_updated=datetime.now(timezone.utc)
                )
                
                created_usage = await self.create(token_usage)
                return created_usage
                
        except Exception as e:
            print(f"Error in update_token_usage: {e}")
            raise
    
    async def create_token_usage(self, session_id: str, initial_usage: Optional[Dict[str, Any]] = None) -> SessionTokenUsage:
        """
        Create a new token usage record for a session.
        
        Args:
            session_id: Session recording UUID
            initial_usage: Optional initial usage data
            
        Returns:
            SessionTokenUsage: The created token usage record
        """
        try:
            if initial_usage:
                token_usage = SessionTokenUsage(
                    session_recording_id=session_id,
                    total_tokens=initial_usage.get("totalTokenCount", 0) or 0,
                    prompt_tokens=initial_usage.get("promptTokenCount", 0) or 0,
                    response_tokens=initial_usage.get("responseTokenCount", 0) or 0,
                    cached_content_tokens=initial_usage.get("cachedContentTokenCount", 0) or 0,
                    tool_use_prompt_tokens=initial_usage.get("toolUsePromptTokenCount", 0) or 0,
                    thoughts_tokens=initial_usage.get("thoughtsTokenCount", 0) or 0,
                    last_updated=datetime.now(timezone.utc)
                )
            else:
                token_usage = SessionTokenUsage(
                    session_recording_id=session_id,
                    total_tokens=0,
                    prompt_tokens=0,
                    response_tokens=0,
                    cached_content_tokens=0,
                    tool_use_prompt_tokens=0,
                    thoughts_tokens=0,
                    last_updated=datetime.now(timezone.utc)
                )
            
            created_usage = await self.create(token_usage)
            return created_usage
            
        except Exception as e:
            print(f"Error in create_token_usage: {e}")
            raise
    
    async def delete_by_session_id(self, session_id: str) -> bool:
        """
        Delete token usage record for a session.
        
        Args:
            session_id: Session recording UUID
            
        Returns:
            True if deletion was successful, False if record not found
        """
        try:
            existing_usage = await self.get_by_session_id(session_id)
            
            if existing_usage:
                await self.session.delete(existing_usage)
                await self.session.commit()
                return True
            
            return False
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise