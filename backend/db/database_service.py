"""
Unified database service that abstracts database implementation details.
"""

import logging
import os
import asyncio
from typing import Dict, Any, List, Optional, Union
from .database_factory import DatabaseFactory
from .base import DatabaseInterface

logger = logging.getLogger(__name__)
from .repositories import (
    OrganizationRepository,
    WalkthroughRepository, SessionRecordingRepository, KnowledgeSourceRepository,
    ProcessingErrorRepository
)

class DatabaseService:
    """Unified database service that abstracts implementation details."""
    
    def __init__(self):
        self._database = None
        self._database_type = None
        self._repositories = {}
        self._connected = False
        self._connection_attempts = 0
        self._max_retries = 3
    
    @property
    def database(self) -> DatabaseInterface:
        """Get the current database instance."""
        if self._database is None:
            self._database = DatabaseFactory.create_database()
            self._database_type = DatabaseFactory.get_current_database_type()
        return self._database
    
    @property
    def database_type(self) -> str:
        """Get the current database type."""
        if self._database_type is None:
            self._database_type = DatabaseFactory.get_current_database_type()
        return self._database_type
    
    async def _ensure_connected(self):
        """Ensure database is connected before operations."""
        if not self._connected:
            logger.info("Ensuring database connection for %s...", self.database_type)
            await self._connect_with_retry()
    
    async def _connect_with_retry(self):
        """Connect to database with retry logic."""
        last_error = None
        
        for attempt in range(self._max_retries):
            try:
                await self.connect()
                self._connection_attempts = 0  # Reset on success
                return
            except Exception as e:
                last_error = e
                self._connection_attempts += 1
                
                if attempt < self._max_retries - 1:
                    # Wait before retry (exponential backoff)
                    wait_time = min(2 ** attempt, 10)  # Max 10 seconds
                    logger.warning("Database connection attempt %d failed, retrying in %ds...", attempt + 1, wait_time)
                    await asyncio.sleep(wait_time)
                else:
                    logger.error("Database connection failed after %d attempts", self._max_retries)
                    raise ConnectionError(f"Failed to connect to {self.database_type} database after {self._max_retries} attempts: {str(last_error)}")
    
    async def connect(self):
        """Connect to the database."""
        if not self._connected:
            try:
                await self.database.connect()
                self._connected = True
                logger.info("Connected to %s database", self.database_type)
            except Exception as e:
                self._connected = False
                raise ConnectionError(f"Failed to connect to {self.database_type} database: {str(e)}")
    
    async def disconnect(self):
        """Disconnect from the database."""
        if self._connected:
            try:
                await self.database.disconnect()
                self._connected = False
                logger.info("Disconnected from %s database", self.database_type)
            except Exception as e:
                logger.warning("Failed to disconnect from %s database: %s", self.database_type, e)
                self._connected = False
    
    async def health_check(self) -> bool:
        """Check database health."""
        try:
            await self._ensure_connected()
            return await self.database.health_check()
        except Exception:
            return False
    
    def is_connected(self) -> bool:
        """Check if database is currently connected."""
        return self._connected
    
    def get_connection_info(self) -> Dict[str, Any]:
        """Get database connection information."""
        return {
            "type": self.database_type,
            "connected": self._connected,
            "connection_attempts": self._connection_attempts
        }
    
    # Organization operations
    async def get_organization_by_client_key(self, client_key: str) -> Optional[Dict[str, Any]]:
        """Get organization by client key."""
        await self._ensure_connected()
        
        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = OrganizationRepository(session)
            org = await repo.get_by_client_key(client_key)
            return org.to_dict() if org else None
    
    async def get_organization_by_id(self, org_id: str) -> Optional[Dict[str, Any]]:
        """Get organization by ID."""
        await self._ensure_connected()
        
        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = OrganizationRepository(session)
            org = await repo.get_by_id(org_id)
            return org.to_dict() if org else None

    # Walkthrough operations
    async def get_walkthrough_by_id(self, walkthrough_id: str) -> Optional[Dict[str, Any]]:
        """Get walkthrough by ID."""
        await self._ensure_connected()
        
        from .postgres.postgres_session import get_postgres_session
        from .repositories.walkthrough_repository import WalkthroughRepository
        
        try:
            async with get_postgres_session() as session:
                repo = WalkthroughRepository(session)
                walkthrough = await repo.get_by_id(walkthrough_id)
                
                if walkthrough:
                    return walkthrough.to_dict()
                else:
                    return None
                    
        except Exception as e:
            logger.error("Error in get_walkthrough_by_id: %s", e)
            raise
    
    async def update_walkthrough_status(self, walkthrough_id: str, status: str, context: Optional[Dict] = None, error: Optional[str] = None) -> bool:
        """Update walkthrough status."""
        await self._ensure_connected()
        
        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = WalkthroughRepository(session)
            result = await repo.update_status(walkthrough_id, status, context, error)
            return result is not None

    # Session recording operations
    async def get_session_recording(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get session recording by session ID."""
        await self._ensure_connected()

        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = SessionRecordingRepository(session)
            session_rec = await repo.get_by_session_id(session_id)
            return session_rec.to_dict() if session_rec else None

    # Knowledge source operations
    async def get_knowledge_sources_by_organization(self, organization_id: str) -> List[Dict[str, Any]]:
        """Get knowledge sources for an organization."""
        await self._ensure_connected()
        
        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = KnowledgeSourceRepository(session)
            sources = await repo.get_by_organization_id(organization_id)
            return [s.to_dict() for s in sources]
    
    async def get_pages_by_knowledge_source(self, knowledge_source_id: str) -> List[Dict[str, Any]]:
        """Get pages for a knowledge source (deprecated - pages table removed)."""
        # Pages table was removed, return empty list for backwards compatibility
        return []
    
    # Error logging
    async def log_processing_error(self, error_type: str, error_message: str, stack_trace: Optional[str] = None, context: Optional[Dict] = None):
        """Log a processing error."""
        await self._ensure_connected()
        
        error_data = {
            "error_type": error_type,
            "error_message": error_message,
            "stack_trace": stack_trace,
            "context": context
        }
        
        from .postgres.postgres_session import get_postgres_session
        async with get_postgres_session() as session:
            repo = ProcessingErrorRepository(session)
            await repo.create(error_data)

# Global database service instance
database_service = DatabaseService()  