from pydantic import BaseModel
from typing import Optional, Any, Dict, List
from datetime import datetime


class WalkthroughProcessRequest(BaseModel):
    """Request model for processing walkthrough video."""
    walkthrough_id: str


class WalkthroughStatusResponse(BaseModel):
    """Response model for walkthrough status."""
    status: str
    message: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    
    class Config:
        from_attributes = True


class WalkthroughResponse(BaseModel):
    """Response model for a single walkthrough."""
    id: str
    organization_id: str
    user_id: str
    title: str
    description: Optional[str] = None
    video_url: str
    video_storage_path: str
    file_name: str
    thumbnail_url: Optional[str] = None
    status: str  # 'uploading', 'processing', 'completed', 'failed'
    context: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class WalkthroughListResponse(BaseModel):
    """Response model for walkthrough list."""
    walkthroughs: List[WalkthroughResponse]
    total: int


class WalkthroughCreateRequest(BaseModel):
    """Request model for creating walkthrough."""
    title: str
    description: Optional[str] = None
    video_url: str
    video_storage_path: str
    file_name: str


class WalkthroughCreateResponse(BaseModel):
    """Response model for walkthrough creation."""
    id: str
    message: str


class WalkthroughUpdateRequest(BaseModel):
    """Request model for updating walkthrough."""
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    context: Optional[str] = None


class WalkthroughDeleteResponse(BaseModel):
    """Response model for walkthrough deletion."""
    message: str
    walkthrough_id: str


class WalkthroughUsageResponse(BaseModel):
    """Response model for walkthrough usage check."""
    is_used: bool
    agent_names: List[str]