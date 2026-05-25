"""
Pydantic schemas for Theme API.
"""

from pydantic import BaseModel, Field, field_serializer
from typing import Optional, Any, Dict, List
from datetime import datetime
from uuid import UUID


class ThemeCreateRequest(BaseModel):
    """Request model for creating a theme."""
    name: str = Field(..., min_length=1, max_length=50, description="Theme name")
    styles: Dict[str, Any] = Field(..., description="Theme configuration as JSON")


class ThemeUpdateRequest(BaseModel):
    """Request model for updating a theme."""
    name: Optional[str] = Field(None, min_length=1, max_length=50, description="Theme name")
    styles: Optional[Dict[str, Any]] = Field(None, description="Theme configuration as JSON")


class ThemeResponse(BaseModel):
    """Response model for a single theme."""
    id: UUID
    organization_id: UUID = Field(serialization_alias="organizationId")
    created_by_user_id: Optional[UUID] = Field(None, serialization_alias="createdByUserId")
    name: str
    styles: Dict[str, Any]
    created_at: datetime = Field(serialization_alias="createdAt")
    updated_at: datetime = Field(serialization_alias="updatedAt")

    @field_serializer('id', 'organization_id', 'created_by_user_id')
    def serialize_uuid(self, value: Optional[UUID]) -> Optional[str]:
        """Convert UUID to string for JSON serialization."""
        return str(value) if value is not None else None

    class Config:
        from_attributes = True
        populate_by_name = True


class ThemeListResponse(BaseModel):
    """Response model for theme list."""
    themes: List[ThemeResponse]
    total: int


class ThemeDeleteResponse(BaseModel):
    """Response model for theme deletion."""
    message: str
    theme_id: str
