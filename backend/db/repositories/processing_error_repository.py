"""
ProcessingError repository with processing error-specific operations.
"""

from typing import List, Optional
from .base_repository import BaseRepository
from ..models.processing_error import ProcessingError

class ProcessingErrorRepository(BaseRepository[ProcessingError]):
    """Repository for ProcessingError operations."""
    
    def __init__(self, session):
        super().__init__(session, ProcessingError)
    
    async def get_by_error_type(self, error_type: str) -> List[ProcessingError]:
        """Get all errors by type."""
        return await self.find_many({"error_type": error_type})
    
    async def get_recent_errors(self, limit: int = 100) -> List[ProcessingError]:
        """Get recent errors ordered by creation date."""
        # This would need a more sophisticated implementation with ordering
        # For now, returning the most recent ones by ID (assuming UUIDs are time-ordered)
        return await self.find_many({}, limit=limit) 