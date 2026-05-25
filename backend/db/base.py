"""
Abstract base classes for database operations.
Defines the contract that all database implementations must follow.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Union, TypeVar, Generic
from pydantic import BaseModel

T = TypeVar('T', bound=BaseModel)

class DatabaseInterface(ABC):
    """Abstract base class for database operations."""
    
    @abstractmethod
    async def connect(self) -> None:
        """Establish database connection."""
        pass
    
    @abstractmethod
    async def disconnect(self) -> None:
        """Close database connection."""
        pass
    
    @abstractmethod
    async def health_check(self) -> bool:
        """Check database health/connectivity."""
        pass

class RepositoryInterface(ABC, Generic[T]):
    """Abstract base class for repository operations."""
    
    @abstractmethod
    async def create(self, data: T) -> T:
        """Create a new record."""
        pass
    
    @abstractmethod
    async def get_by_id(self, id: str) -> Optional[T]:
        """Get record by ID."""
        pass
    
    @abstractmethod
    async def get_all(self, filters: Optional[Dict[str, Any]] = None) -> List[T]:
        """Get all records with optional filters."""
        pass
    
    @abstractmethod
    async def update(self, id: str, data: Dict[str, Any]) -> Optional[T]:
        """Update a record."""
        pass
    
    @abstractmethod
    async def delete(self, id: str) -> bool:
        """Delete a record."""
        pass
    
    @abstractmethod
    async def exists(self, id: str) -> bool:
        """Check if a record exists."""
        pass

class QueryBuilder(ABC):
    """Abstract base class for building database queries."""
    
    @abstractmethod
    def where(self, field: str, operator: str, value: Any) -> 'QueryBuilder':
        """Add a where clause."""
        pass
    
    @abstractmethod
    def limit(self, limit: int) -> 'QueryBuilder':
        """Add a limit clause."""
        pass
    
    @abstractmethod
    def order_by(self, field: str, direction: str = "asc") -> 'QueryBuilder':
        """Add an order by clause."""
        pass
    
    @abstractmethod
    async def execute(self) -> List[Dict[str, Any]]:
        """Execute the query and return results."""
        pass 