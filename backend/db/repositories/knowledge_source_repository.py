"""
KnowledgeSource repository with knowledge source-specific operations - Firestore compatible.
"""

from datetime import datetime, timezone
from typing import List, Optional, Dict, Any
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, and_, or_
from sqlalchemy.orm import selectinload
from .base_repository import BaseRepository
from ..models.knowledge_source import KnowledgeSource

class KnowledgeSourceRepository(BaseRepository[KnowledgeSource]):
    """Repository for KnowledgeSource operations - Firestore compatible."""
    
    def __init__(self, session: AsyncSession):
        super().__init__(session, KnowledgeSource)
    
    async def get_by_organization_id(self, organization_id: UUID) -> List[KnowledgeSource]:
        """Get all knowledge sources for an organization."""
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.organization_id == organization_id)
        )
        return result.scalars().all()
    
    async def get_by_user_id(self, user_id: UUID) -> List[KnowledgeSource]:
        """Get all knowledge sources for a user - Firestore compatible."""
        result = await self.session.execute(
            select(KnowledgeSource)
            .where(KnowledgeSource.created_by_user_id == user_id)
            .order_by(KnowledgeSource.created_at.desc())
        )
        return result.scalars().all()
    
    async def get_by_source_type(self, source_type: str) -> List[KnowledgeSource]:
        """Get all knowledge sources by type."""
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.type == source_type)
        )
        return result.scalars().all()
    
    async def get_by_name(self, name: str) -> Optional[KnowledgeSource]:
        """Get knowledge source by name."""
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.name == name)
        )
        return result.scalar_one_or_none()
    
    async def find_by_resource_id_and_organization(
        self, 
        resource_id: str, 
        organization_id: str
    ) -> Optional[KnowledgeSource]:
        """
        Find knowledge source by crawler_session_id or source_url and organization.
        Used by Hyperspell webhook to locate knowledge sources.
        """
        try:
            org_uuid = UUID(organization_id) if isinstance(organization_id, str) else organization_id
        except ValueError:
            # If organization_id is not a valid UUID, try legacy Firestore ID lookup
            # This would require another method or we can search by string directly
            return None
        
        # First try by crawler_session_id
        result = await self.session.execute(
            select(KnowledgeSource).where(
                and_(
                    KnowledgeSource.crawler_session_id == resource_id,
                    KnowledgeSource.organization_id == org_uuid
                )
            ).limit(1)
        )
        knowledge_source = result.scalar_one_or_none()
        
        if knowledge_source:
            return knowledge_source
        
        # If not found, try by source_url
        result = await self.session.execute(
            select(KnowledgeSource).where(
                and_(
                    KnowledgeSource.source_url == resource_id,
                    KnowledgeSource.organization_id == org_uuid
                )
            ).limit(1)
        )
        return result.scalar_one_or_none()
    
    async def update_status_by_id(
        self, 
        knowledge_source_id: UUID, 
        status: str,
        additional_updates: Dict[str, Any] = None
    ) -> bool:
        """Update knowledge source status by ID."""
        try:
            updates = {
                "status": status,
                "ui_status": self._derive_ui_status(status),
                "updated_at": datetime.now(timezone.utc)
            }
            
            # Add any additional updates
            if additional_updates:
                updates.update(additional_updates)
            
            await self.session.execute(
                update(KnowledgeSource)
                .where(KnowledgeSource.id == knowledge_source_id)
                .values(**updates)
            )
            await self.session.commit()
            return True
            
        except Exception as e:
            await self.session.rollback()
            return False
    
    async def add_knowledge_source_request(
        self, 
        user_id: UUID, 
        organization_id: UUID, 
        source_data: Dict[str, Any]
    ) -> KnowledgeSource:
        """Add new knowledge source request - Firestore compatible."""
        # Derive UI fields from status
        ui_status = self._derive_ui_status(source_data.get('status', 'queued'))
        
        # Prepare metadata
        metadata = source_data.get('metadata', {})
        if 'created_at' not in metadata:
            metadata['created_at'] = datetime.now(timezone.utc).isoformat()
        if 'updated_at_firestore' not in metadata:
            metadata['updated_at_firestore'] = datetime.now(timezone.utc).isoformat()
        
        knowledge_source = KnowledgeSource(
            created_by_user_id=user_id,
            organization_id=organization_id,
            name=source_data['name'],
            type=source_data['type'],
            source_url=source_data.get('source_url'),
            crawler_service=source_data.get('crawler_service'),
            crawler_session_id=source_data.get('crawler_session_id'),
            status=source_data.get('status', 'queued'),
            ui_status=ui_status,
            weight=source_data.get('weight', 1.0),
            #metadata=metadata,
            #content_summary=source_data.get('content_summary')
        )
        
        self.session.add(knowledge_source)
        await self.session.commit()
        await self.session.refresh(knowledge_source)
        return knowledge_source
    
    async def update_knowledge_source_request(
        self, 
        doc_id: str, 
        updates: Dict[str, Any]
    ) -> Optional[KnowledgeSource]:
        """Update existing knowledge source request - Firestore compatible."""
        knowledge_source = await self.get_by_id(doc_id)
        if not knowledge_source:
            return None
        
        # Handle metadata updates
        if 'metadata' in updates:
            current_metadata = knowledge_source.metadata or {}
            metadata_updates = updates.pop('metadata')
            current_metadata.update(metadata_updates)
            updates['metadata'] = current_metadata
        
        # Always update firestore timestamp
        #if 'metadata' not in updates:
        #    updates['metadata'] = knowledge_source.metadata or {}
        #updates['metadata']['updated_at_firestore'] = datetime.now(timezone.utc).isoformat()
        
        # Derive UI status if status is being updated
        if 'status' in updates:
            updates['ui_status'] = self._derive_ui_status(updates['status'])
        
        updates['updated_at'] = datetime.now(timezone.utc)
        
        await self.session.execute(
            update(KnowledgeSource)
            .where(KnowledgeSource.id == UUID(doc_id))
            .values(**updates)
        )
        await self.session.commit()
        return await self.get_by_id(doc_id)
    
    async def update_knowledge_source_name(self, doc_id: str, new_name: str) -> Optional[KnowledgeSource]:
        """Update knowledge source name - Firestore compatible."""
        if not new_name or not new_name.strip():
            raise ValueError('New name cannot be empty')
        
        updates = {
            'name': new_name.strip(),
            'updated_at': datetime.now(timezone.utc)
        }
        
        # Update metadata timestamp
        knowledge_source = await self.get_by_id(doc_id)
        if knowledge_source:
            metadata = knowledge_source.metadata or {}
            metadata['updated_at_firestore'] = datetime.now(timezone.utc).isoformat()
            updates['metadata'] = metadata
        
        await self.session.execute(
            update(KnowledgeSource)
            .where(KnowledgeSource.id == UUID(doc_id))
            .values(**updates)
        )
        await self.session.commit()
        return await self.get_by_id(doc_id)
    
    async def get_knowledge_source_details(self, knowledge_source_id: str) -> Optional[KnowledgeSource]:
        """Get knowledge source details - Firestore compatible."""
        return await self.get_by_id(knowledge_source_id)
    
    async def delete_knowledge_source(self, knowledge_source_id: str) -> bool:
        """Delete knowledge source - Firestore compatible."""
        result = await self.session.execute(
            delete(KnowledgeSource).where(KnowledgeSource.id == UUID(knowledge_source_id))
        )
        await self.session.commit()
        return result.rowcount > 0
    
    async def get_by_status(self, status: str) -> List[KnowledgeSource]:
        """Get knowledge sources by status."""
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.status == status)
        )
        return result.scalars().all()
    
    async def get_by_crawler_service(self, service: str) -> List[KnowledgeSource]:
        """Get knowledge sources by crawler service."""
        result = await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.crawler_service == service)
        )
        return result.scalars().all()
    
    async def get_with_processed_pages(self, knowledge_source_id: str) -> Optional[KnowledgeSource]:
        """Get knowledge source with its processed pages."""
        result = await self.session.execute(
            select(KnowledgeSource)
            .options(selectinload(KnowledgeSource.processed_pages))
            .where(KnowledgeSource.id == UUID(knowledge_source_id))
        )
        return result.scalar_one_or_none()
    
    def _derive_ui_status(self, status: str) -> str:
        """Derive UI status from main status - Firestore compatible."""
        status_mapping = {
            'processing': 'processing',
            'ready': 'synced',
            'error': 'needsAttention',
            'queued': 'queued'
        }
        return status_mapping.get(status, 'queued') 