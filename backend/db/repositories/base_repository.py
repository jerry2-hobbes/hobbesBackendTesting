"""
Base repository class with common CRUD operations.
"""

from typing import Dict, Any, List, Optional, Type, TypeVar
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from sqlalchemy.orm import selectinload
from ..base import RepositoryInterface
from ..models.base import BaseModel

T = TypeVar('T', bound=BaseModel)

class BaseRepository(RepositoryInterface[T]):
    """Base repository with common CRUD operations."""
    
    def __init__(self, session: AsyncSession, model_class: Type[T]):
        self.session = session
        self.model_class = model_class
    
    async def create(self, data: T | Dict[str, Any]) -> T:
        """Create a new record."""
        if isinstance(data, dict):
            instance = self.model_class(**data)
        else:
            instance = data
        
        self.session.add(instance)
        await self.session.commit()
        await self.session.refresh(instance)
        return instance
    
    async def get_by_id(self, id: str) -> Optional[T]:
        """Get record by ID."""
        result = await self.session.execute(
            select(self.model_class).where(self.model_class.id == id)
        )
        return result.scalar_one_or_none()
    
    async def get_all(self, filters: Optional[Dict[str, Any]] = None) -> List[T]:
        """Get all records with optional filters."""
        query = select(self.model_class)
        
        if filters:
            for field, value in filters.items():
                if hasattr(self.model_class, field):
                    query = query.where(getattr(self.model_class, field) == value)
        
        result = await self.session.execute(query)
        return result.scalars().all()
    
    async def update(self, id: str, data: Dict[str, Any]) -> Optional[T]:
        """Update a record."""
        await self.session.execute(
            update(self.model_class)
            .where(self.model_class.id == id)
            .values(**data)
        )
        await self.session.commit()
        return await self.get_by_id(id)
    
    async def delete(self, id: str) -> bool:
        """Delete a record."""
        result = await self.session.execute(
            delete(self.model_class).where(self.model_class.id == id)
        )
        await self.session.commit()
        return result.rowcount > 0
    
    async def exists(self, id: str) -> bool:
        """Check if a record exists."""
        result = await self.session.execute(
            select(self.model_class.id).where(self.model_class.id == id)
        )
        return result.scalar_one_or_none() is not None
    
    async def find_one(self, filters: Dict[str, Any]) -> Optional[T]:
        """Find one record matching the filters."""
        query = select(self.model_class)
        
        for field, value in filters.items():
            if hasattr(self.model_class, field):
                query = query.where(getattr(self.model_class, field) == value)
        
        result = await self.session.execute(query)
        return result.scalar_one_or_none()
    
    async def find_many(self, filters: Dict[str, Any], limit: Optional[int] = None) -> List[T]:
        """Find multiple records matching the filters."""
        query = select(self.model_class)
        
        for field, value in filters.items():
            if hasattr(self.model_class, field):
                query = query.where(getattr(self.model_class, field) == value)
        
        if limit:
            query = query.limit(limit)
        
        result = await self.session.execute(query)
        return result.scalars().all() 