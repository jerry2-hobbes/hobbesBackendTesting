"""
Base SQLAlchemy model with common fields and methods.
"""

from sqlalchemy import Column, String, DateTime, Text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.sql import func
from datetime import datetime
import uuid

Base = declarative_base()

class BaseModel(Base):
    """Abstract base model with common fields."""
    
    __abstract__ = True
    
    # Use String(36) for UUID compatibility - can be overridden by subclasses
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        from sqlalchemy import inspect as sa_inspect
        result = {}
        # Build DB-column-name → Python-attribute-name mapping via the ORM mapper
        # (handles cases like: extra_metadata = Column("metadata", ...))
        try:
            mapper = sa_inspect(self.__class__).mapper
            col_to_attr = {
                col.name: attr.key
                for attr in mapper.column_attrs
                for col in attr.columns
            }
        except Exception:
            col_to_attr = {}
        for column in self.__table__.columns:
            attr_key = col_to_attr.get(column.name, column.name)
            value = getattr(self, attr_key)
            # Handle UUID fields by converting to string
            if hasattr(value, '__class__') and 'UUID' in str(value.__class__):
                result[column.name] = str(value) if value else None
            # Handle datetime fields
            elif isinstance(value, datetime):
                result[column.name] = value.isoformat() if value else None
            else:
                result[column.name] = value
        return result
    
    @classmethod
    def from_dict(cls, data: dict):
        """Create model instance from dictionary."""
        # Filter out None values to avoid conflicts with non-nullable fields
        filtered_data = {k: v for k, v in data.items() if v is not None}
        return cls(**filtered_data) 