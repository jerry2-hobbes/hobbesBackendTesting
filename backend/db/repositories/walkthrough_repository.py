"""
Walkthrough repository with walkthrough-specific operations.
"""

import logging
from typing import List, Optional, Dict, Any
from sqlalchemy import select, and_, desc
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.walkthrough import Walkthrough

logger = logging.getLogger(__name__)

class WalkthroughRepository(BaseRepository[Walkthrough]):
    """Repository for Walkthrough operations."""
    
    def __init__(self, session):
        super().__init__(session, Walkthrough)
    
    async def get_by_id(self, id: str) -> Optional[Walkthrough]:
        """Get walkthrough by ID."""
        try:
            result = await super().get_by_id(id)
            return result
        except Exception as e:
            logger.error("Error in get_by_id: %s", e)
            raise
        
    async def get_by_legacy_firestore_id(self, legacy_firestore_id: str) -> Optional[Walkthrough]:
        """Get walkthrough by Legacy Firestore ID."""
        try:
            stmt = select(self.model_class).where(self.model_class.legacy_firestore_id == legacy_firestore_id)
            result = await self.session.execute(stmt)
            return result.scalar_one_or_none()
        except Exception as e:
            logger.error("Error in get_by_legacy_firestore_id: %s", e)
            raise
    
    async def get_by_status(self, status: str) -> List[Walkthrough]:
        """Get all walkthroughs by status."""
        return await self.find_many({"status": status})
    
    async def get_pending_walkthroughs(self) -> List[Walkthrough]:
        """Get all pending walkthroughs."""
        return await self.get_by_status("pending")
    
    async def get_processing_walkthroughs(self) -> List[Walkthrough]:
        """Get all processing walkthroughs."""
        return await self.get_by_status("processing")
    
    async def get_completed_walkthroughs(self) -> List[Walkthrough]:
        """Get all completed walkthroughs."""
        return await self.get_by_status("completed")
    
    async def get_failed_walkthroughs(self) -> List[Walkthrough]:
        """Get all failed walkthroughs."""
        return await self.get_by_status("failed")
    
    async def update_status(self, walkthrough_id: str, status: str, context: Optional[dict] = None, error: Optional[str] = None) -> Optional[Walkthrough]:
        """Update walkthrough status and optionally context/error."""
        update_data = {"status": status}
        if context is not None:
            update_data["context"] = context
        if error is not None:
            update_data["error"] = error
        
        return await self.update(walkthrough_id, update_data)
    
    async def get_by_organization_id(self, organization_id: str, limit: int = 50, offset: int = 0) -> List[Walkthrough]:
        """Get walkthroughs by organization ID with pagination."""
        try:
            stmt = (
                select(self.model_class)
                .where(self.model_class.organization_id == organization_id)
                .order_by(desc(self.model_class.created_at))
                .limit(limit)
                .offset(offset)
                .options(selectinload(self.model_class.organization))
            )
            
            result = await self.session.execute(stmt)
            return result.scalars().all()
            
        except Exception as e:
            logger.error("Error in get_by_organization_id: %s", e)
            raise
    
    async def create_walkthrough(self, walkthrough_data: Dict[str, Any]) -> Walkthrough:
        """Create a new walkthrough."""
        try:
            walkthrough = Walkthrough(**walkthrough_data)
            self.session.add(walkthrough)
            await self.session.commit()
            await self.session.refresh(walkthrough)
            return walkthrough
            
        except Exception as e:
            logger.error("Error in create_walkthrough: %s", e)
            await self.session.rollback()
            raise
    
    async def update_by_legacy_firestore_id(self, legacy_firestore_id: str, update_data: Dict[str, Any]) -> Optional[Walkthrough]:
        """Update walkthrough by legacy Firestore ID."""
        try:
            stmt = select(self.model_class).where(self.model_class.legacy_firestore_id == legacy_firestore_id)
            result = await self.session.execute(stmt)
            walkthrough = result.scalar_one_or_none()
            
            if not walkthrough:
                return None
            
            for key, value in update_data.items():
                if hasattr(walkthrough, key):
                    setattr(walkthrough, key, value)
            
            await self.session.commit()
            await self.session.refresh(walkthrough)
            return walkthrough
            
        except Exception as e:
            logger.error("Error in update_by_legacy_firestore_id: %s", e)
            await self.session.rollback()
            raise
    
    async def delete_by_legacy_firestore_id(self, legacy_firestore_id: str) -> bool:
        """Delete walkthrough by legacy Firestore ID."""
        try:
            stmt = select(self.model_class).where(self.model_class.legacy_firestore_id == legacy_firestore_id)
            result = await self.session.execute(stmt)
            walkthrough = result.scalar_one_or_none()
            
            if not walkthrough:
                return False
            
            await self.session.delete(walkthrough)
            await self.session.commit()
            return True
            
        except Exception as e:
            logger.error("Error in delete_by_legacy_firestore_id: %s", e)
            await self.session.rollback()
            raise 
        
    async def delete_by_id(self, id: str) -> bool:
        """Delete walkthrough by legacy Firestore ID."""
        try:
            stmt = select(self.model_class).where(self.model_class.id == id)
            result = await self.session.execute(stmt)
            walkthrough = result.scalar_one_or_none()
            
            if not walkthrough:
                return False
            
            await self.session.delete(walkthrough)
            await self.session.commit()
            return True
            
        except Exception as e:
            logger.error("Error in delete_by_id: %s", e)
            await self.session.rollback()
            raise
