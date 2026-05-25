"""
User context service that provides user context-related operations.
"""

import asyncio
from typing import Dict, Any, Optional
from .database_service import database_service

class UserContextService:
    """Service for user context operations."""
    
    @staticmethod
    async def update_user_company_context(user_id: str, company_context: Dict[str, Any]) -> bool:
        """Update user company context."""
        try:
            # For PostgreSQL, we might want to store this in a dedicated user_contexts table
            # For now, we'll use the generic document creation approach
            from .postgres.postgres_session import get_postgres_session
            
            async with get_postgres_session() as session:
                # Check if we have a user_contexts table or similar
                # For now, we'll create a generic document
                context_data = {
                    "user_id": user_id,
                    "company_context": company_context,
                    "updated_at": asyncio.get_event_loop().time()
                }
                
                # You might want to create a proper UserContext model and repository
                # For now, we'll use the generic approach
                return await database_service.database.create_document("user_contexts", context_data) is not None
                
        except Exception as e:
            await database_service.log_processing_error(
                "UserContextUpdateError",
                f"Failed to update user company context: {str(e)}",
                context={"user_id": user_id}
            )
            return False
    
    @staticmethod
    async def get_user_company_context(user_id: str) -> Optional[Dict[str, Any]]:
        """Get user company context."""
        try:
            # For PostgreSQL, retrieve from user_contexts table
            # For now, we'll use the generic approach
            return await database_service.database.get_document_data("user_contexts", user_id)
                
        except Exception as e:
            await database_service.log_processing_error(
                "UserContextRetrievalError",
                f"Failed to get user company context: {str(e)}",
                context={"user_id": user_id}
            )
            return None
    
    @staticmethod
    async def update_user_preferences(user_id: str, preferences: Dict[str, Any]) -> bool:
        """Update user preferences."""
        try:
            # For PostgreSQL, store in user_preferences table
            preference_data = {
                "user_id": user_id,
                "preferences": preferences,
                "updated_at": asyncio.get_event_loop().time()
            }
            
            return await database_service.database.create_document("user_preferences", preference_data) is not None
                
        except Exception as e:
            await database_service.log_processing_error(
                "UserPreferencesUpdateError",
                f"Failed to update user preferences: {str(e)}",
                context={"user_id": user_id}
            )
            return False

# Global instance
user_context_service = UserContextService() 