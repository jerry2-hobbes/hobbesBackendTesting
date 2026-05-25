"""
Storage-related Pydantic schemas for file upload/download operations.
"""

from typing import Optional, Literal
from pydantic import BaseModel, Field
from fastapi import UploadFile


class FileUploadResponse(BaseModel):
    """Response schema for file upload operations."""
    url: str = Field(..., description="Public URL of the uploaded file")
    storage_path: str = Field(..., alias="storagePath", description="Internal storage path")
    file_size: Optional[int] = Field(None, alias="fileSize", description="File size in bytes")
    content_type: Optional[str] = Field(None, alias="contentType", description="MIME type of the file")
    message: Optional[str] = Field(default="File uploaded successfully", description="Success message")


class FileDeleteResponse(BaseModel):
    """Response schema for file deletion operations."""
    message: str = Field(..., description="Deletion confirmation message")
    storage_path: str = Field(..., alias="storagePath", description="Path of deleted file")


class StorageUrlResponse(BaseModel):
    """Response schema for getting file URLs."""
    url: str = Field(..., description="Public URL of the file")
    expires_at: Optional[str] = Field(None, alias="expiresAt", description="URL expiration time")


class DOMRecordingResponse(BaseModel):
    """Response schema for DOM recording data."""
    data: dict = Field(..., description="DOM recording data")
    storage_path: str = Field(..., alias="storagePath", description="Storage path of the file")


class StorageStatsResponse(BaseModel):
    """Response schema for storage statistics."""
    total_files: Optional[int] = Field(..., alias="totalFiles", description="Total number of files")
    total_size: Optional[int] = Field(..., alias="totalSize", description="Total size in bytes")
    organization_id: Optional[str] = Field(..., alias="organizationId", description="Organization ID")


# File type enums for validation
FileType = Literal[
    "agent_logo", 
    "agent_icon", 
    "walkthrough_video", 
    "organization_logo", 
    "dom_recording",
    "session_recording"
]


class UploadRequest(BaseModel):
    """Base request schema for file uploads."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    file_type: FileType = Field(..., alias="fileType", description="Type of file being uploaded")
    agent_key: Optional[str] = Field(None, alias="agentKey", description="Agent key for agent-related files")


# Specific upload request schemas
class AgentLogoUploadRequest(BaseModel):
    """Request schema for agent logo uploads."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")
    agent_key: str = Field(..., alias="agentKey", description="Agent key for file path")


class AgentIconUploadRequest(BaseModel):
    """Request schema for agent icon uploads."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")  
    agent_key: str = Field(..., alias="agentKey", description="Agent key for file path")


class WalkthroughVideoUploadRequest(BaseModel):
    """Request schema for walkthrough video uploads."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")


class OrganizationLogoUploadRequest(BaseModel):
    """Request schema for organization logo uploads."""
    organization_id: str = Field(..., alias="organizationId", description="Organization ID")