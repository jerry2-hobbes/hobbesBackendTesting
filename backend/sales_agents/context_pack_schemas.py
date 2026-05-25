"""
Pydantic schemas for context pack API requests and responses.
"""

from typing import Optional
from uuid import UUID
from datetime import datetime

from pydantic import BaseModel, Field, ConfigDict


class ContextPackCreate(BaseModel):
    """Schema for creating a context pack."""

    name: str = Field(..., min_length=1, max_length=255, description="Human-readable name for this context pack")
    context_text: Optional[str] = Field(None, max_length=10000, description="Additional context injected into the agent prompt")
    prefill_name: Optional[str] = Field(None, max_length=255, description="Pre-filled visitor name")
    prefill_email: Optional[str] = Field(None, max_length=255, description="Pre-filled visitor email")
    prefill_phone: Optional[str] = Field(None, max_length=50, description="Pre-filled visitor phone number")
    is_active: bool = Field(default=True, description="Whether this context pack is active")


class ContextPackUpdate(BaseModel):
    """Schema for updating a context pack (all fields optional)."""

    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    context_text: Optional[str] = Field(None, max_length=10000)
    prefill_name: Optional[str] = Field(None, max_length=255)
    prefill_email: Optional[str] = Field(None, max_length=255)
    prefill_phone: Optional[str] = Field(None, max_length=50)
    is_active: Optional[bool] = None


class ContextPackResponse(BaseModel):
    """Schema for context pack response."""

    id: UUID
    organization_id: UUID
    name: str
    context_text: Optional[str]
    prefill_name: Optional[str]
    prefill_email: Optional[str]
    prefill_phone: Optional[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ContextPackPublicResponse(BaseModel):
    """Public-facing context pack data returned to the widget (no internal IDs)."""

    context_text: Optional[str] = None
    prefill_name: Optional[str] = None
    prefill_email: Optional[str] = None
    prefill_phone: Optional[str] = None
