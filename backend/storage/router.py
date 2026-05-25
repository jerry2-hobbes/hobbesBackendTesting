"""
Storage router for handling file uploads using Supabase Storage.
"""

from typing import Optional
from fastapi import APIRouter, File, UploadFile, Form, HTTPException, Depends

from .service import storage_service
from .schemas import FileUploadResponse
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse

router = APIRouter(prefix="/api/storage", tags=["Storage"])


_IMAGE_FILE_TYPES = {
    "agent_logo",
    "agent_icon",
    "organization_logo",
    "background_screenshot",
    "profile_pictures",
    "launcher_thumbnail",
}

_ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/svg+xml",
}

_IMAGE_MAX_SIZE = 5 * 1024 * 1024  # 5 MB


@router.post("/upload", response_model=FileUploadResponse)
async def upload_file(
    organization_id: str = Form(..., alias="organizationId"),
    file_type: str = Form(..., alias="fileType"),
    agent_key: Optional[str] = Form(None, alias="agentKey"),
    file: UploadFile = File(...),
    current_user: UserResponse = Depends(get_current_user),
):
    """Generic file upload endpoint."""
    try:
        ensure_user_org_access(current_user, organization_id)

        # Validate image uploads
        if file_type in _IMAGE_FILE_TYPES:
            if not file.content_type or file.content_type not in _ALLOWED_IMAGE_CONTENT_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail="Unsupported image format. Allowed types: PNG, JPG, WebP, GIF, SVG",
                )
            if file.size is not None and file.size > _IMAGE_MAX_SIZE:
                raise HTTPException(
                    status_code=400,
                    detail="File too large. Maximum size is 5MB",
                )

        return await storage_service.upload_file(file, file_type, organization_id, agent_key)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
