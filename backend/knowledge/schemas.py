"""
Pydantic schemas for knowledge asset API requests and responses.
"""

import ipaddress
import re
from typing import Optional, List, Literal
from urllib.parse import urlparse
from uuid import UUID
from pydantic import BaseModel, Field, field_validator
from datetime import datetime


# ========================================
# REQUEST SCHEMAS
# ========================================

KnowledgeAssetFileType = Literal["pdf", "video", "markdown", "text"]

class UploadUrlRequest(BaseModel):
    """Request a signed upload URL for a knowledge asset file."""
    organization_id: UUID
    filename: str
    file_type: KnowledgeAssetFileType


class UploadUrlResponse(BaseModel):
    """Response with signed upload URL."""
    storage_path: str
    upload_url: str


class CreateFileAssetRequest(BaseModel):
    """Create a file-based knowledge asset (after upload)."""
    organization_id: UUID
    storage_path: str
    filename: str
    file_type: KnowledgeAssetFileType
    title: Optional[str] = None
    file_size_bytes: Optional[int] = None


class BatchFileItem(BaseModel):
    """A single file descriptor within a batch upload request."""
    storage_path: str
    filename: str
    file_type: KnowledgeAssetFileType
    title: Optional[str] = None
    file_size_bytes: Optional[int] = None


class CreateBatchFileAssetRequest(BaseModel):
    """Create multiple file-based knowledge assets in one request."""
    organization_id: UUID
    files: List[BatchFileItem] = Field(..., min_length=1)


class CreateUrlAssetRequest(BaseModel):
    """Create a URL-based knowledge asset."""
    organization_id: UUID
    url: str
    title: Optional[str] = None
    url_type: Literal["landing_page", "documentation"] = "landing_page"

    @field_validator('url')
    @classmethod
    def validate_url(cls, v: str) -> str:
        if not re.match(r'^https?://', v, re.IGNORECASE):
            raise ValueError("URL must use http:// or https:// scheme")
        parsed = urlparse(v)
        hostname = parsed.hostname or ''
        blocked_hosts = {'localhost', '127.0.0.1', '0.0.0.0', '169.254.169.254', '::1'}
        if hostname.lower() in blocked_hosts:
            raise ValueError("URL points to a blocked host")
        try:
            ip = ipaddress.ip_address(hostname)
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                raise ValueError("URL points to a private/reserved IP address")
        except ValueError as e:
            if "private" in str(e) or "blocked" in str(e):
                raise
        return v


class UpdateAssetRequest(BaseModel):
    """Update an existing knowledge asset."""
    title: Optional[str] = None
    summary: Optional[str] = None


class RefreshAssetRequest(BaseModel):
    """Refresh an asset from its persisted source."""
    mode: Literal["refresh", "full_recrawl"] = "refresh"


# ========================================
# RESPONSE SCHEMAS
# ========================================

class KnowledgeAssetResponse(BaseModel):
    """Single knowledge asset response."""
    id: UUID
    organization_id: UUID
    documentation_source_id: Optional[UUID] = None
    documentation_page_count: Optional[int] = None
    documentation_crawl_status: Optional[str] = None
    documentation_crawl_error_message: Optional[str] = None
    documentation_last_crawled_at: Optional[datetime] = None
    documentation_pages: Optional[List[dict]] = None
    asset_type: str
    title: Optional[str] = None
    filename: Optional[str] = None
    url: Optional[str] = None
    url_type: Optional[str] = None
    file_size_bytes: Optional[int] = None
    summary: Optional[str] = None
    processing_status: str
    processing_error: Optional[str] = None
    facets: Optional[dict] = None
    created_at: datetime
    updated_at: datetime
    processed_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class KnowledgeAssetListResponse(BaseModel):
    """Response for listing knowledge assets."""
    assets: List[KnowledgeAssetResponse]
    total_count: int
    limit: int
    offset: int
