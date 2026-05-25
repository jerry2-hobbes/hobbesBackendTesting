"""
Storage service for handling file uploads/downloads using Supabase Storage.
"""

import os
import re
import unicodedata
import logging
from typing import Dict, Iterable, Optional
from datetime import datetime, timedelta, timezone
import mimetypes
from supabase import create_client, Client
from fastapi import UploadFile, HTTPException
import json
import httpx

from .schemas import (
    FileUploadResponse, FileDeleteResponse, StorageUrlResponse, 
    DOMRecordingResponse, StorageStatsResponse
)

logger = logging.getLogger(__name__)


class StorageService:
    """Service for handling file storage operations with Supabase."""

    ORG_DELETE_PREFIX_TEMPLATES = (
        "agent_logos/{organization_id}",
        "agent_icons/{organization_id}",
        "walkthroughs/{organization_id}",
        "product_videos/{organization_id}",
        "organization_logos/{organization_id}",
        "dom_recordings/{organization_id}",
        "session_recordings/{organization_id}",
        "temp/videos/{organization_id}",
        "temp/pdfs/{organization_id}",
        "knowledge_assets/{organization_id}",
        "background_screenshots/{organization_id}",
        "launcher_thumbnails/{organization_id}",
        "misc/{organization_id}",
    )
    
    def __init__(self):
        """Initialize Supabase client."""
        supabase_url = os.getenv("SUPABASE_URL")
        # Try service role key first, fallback to anon key
        supabase_key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_ANON_KEY")
        
        if not supabase_url or not supabase_key:
            raise ValueError("SUPABASE_URL and either SUPABASE_SERVICE_KEY or SUPABASE_ANON_KEY environment variables are required")
        
        self.supabase: Client = create_client(supabase_url, supabase_key)
        self.supabase_key = supabase_key
        self.supabase_url = supabase_url.rstrip('/')
        self.bucket_name = os.getenv("SUPABASE_STORAGE_BUCKET", "hobbes-storage")
        self.public_asset_base_url = os.getenv("PUBLIC_ASSET_BASE_URL", "").rstrip("/")

    @staticmethod
    def _sanitize_file_name(file_name: str) -> str:
        """Normalize filenames so storage object paths avoid problematic characters."""
        base_name = os.path.basename(file_name).strip() or "file"
        stem, ext = os.path.splitext(base_name)

        normalized_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
        normalized_ext = unicodedata.normalize("NFKD", ext).encode("ascii", "ignore").decode("ascii")

        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", normalized_stem)
        safe_stem = re.sub(r"-{2,}", "-", safe_stem).strip("._-") or "file"

        safe_ext = re.sub(r"[^A-Za-z0-9.]+", "", normalized_ext.lower())
        if safe_ext and not safe_ext.startswith("."):
            safe_ext = f".{safe_ext}"

        return f"{safe_stem[:120]}{safe_ext[:20]}"
    
    def _generate_file_path(self, file_type: str, organization_id: str, file_name: str, agent_key: Optional[str] = None) -> str:
        """Generate storage path based on file type and organization."""
        timestamp = int(datetime.now(timezone.utc).timestamp())
        safe_file_name = self._sanitize_file_name(file_name)

        if file_type == "agent_logo" and agent_key:
            return f"agent_logos/{organization_id}/{agent_key}_{timestamp}_{safe_file_name}"
        elif file_type == "agent_icon" and agent_key:
            return f"agent_icons/{organization_id}/{agent_key}_{timestamp}_{safe_file_name}"
        elif file_type == "walkthrough_video":
            return f"walkthroughs/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "product_video":
            return f"product_videos/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "organization_logo":
            return f"organization_logos/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "dom_recording":
            return f"dom_recordings/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "session_recording":
            return f"session_recordings/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "temp_video":
            # For onboarding video temporary storage (deleted after processing)
            return f"temp/videos/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "temp_pdf":
            # For onboarding PDF temporary storage (deleted after processing)
            return f"temp/pdfs/{organization_id}/{timestamp}_{safe_file_name}"
        elif file_type == "knowledge_asset_pdf":
            # Permanent storage for org-level knowledge PDFs
            return f"knowledge_assets/{organization_id}/pdfs/{timestamp}_{safe_file_name}"
        elif file_type == "knowledge_asset_video":
            # Permanent storage for org-level knowledge videos
            return f"knowledge_assets/{organization_id}/videos/{timestamp}_{safe_file_name}"
        elif file_type == "knowledge_asset_text":
            # Permanent storage for org-level markdown and text documents
            return f"knowledge_assets/{organization_id}/documents/{timestamp}_{safe_file_name}"
        elif file_type == "background_screenshot" and agent_key:
            return f"background_screenshots/{organization_id}/{agent_key}_{timestamp}_{safe_file_name}"
        elif file_type == "launcher_thumbnail":
            if agent_key:
                return f"launcher_thumbnails/{organization_id}/{agent_key}_{timestamp}_{safe_file_name}"
            return f"launcher_thumbnails/{organization_id}/{timestamp}_{safe_file_name}"
        else:
            return f"misc/{organization_id}/{timestamp}_{safe_file_name}"
    
    def generate_signed_upload_url(
        self,
        file_type: str,
        organization_id: str,
        filename: str,
        agent_key: Optional[str] = None
    ) -> tuple[str, str]:
        """
        Generate a signed URL for direct client upload to Supabase.

        Returns:
            Tuple of (storage_path, signed_url)
        """
        # Generate storage path
        storage_path = self._generate_file_path(file_type, organization_id, filename, agent_key)

        # Create signed upload URL (valid for 1 hour)
        try:
            response = self.supabase.storage.from_(self.bucket_name).create_signed_upload_url(storage_path)

            # Response format: {'signedUrl': 'https://...', 'token': '...', 'path': '...'}
            # Try multiple field names (Supabase API inconsistencies)
            signed_url = (
                response.get('signedUrl') or
                response.get('signed_url') or
                response.get('signedURL') or
                response.get('url')
            )

            if not signed_url:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to generate signed URL: {response}"
                )

            # storage3 2.22.0 regression: base_url can be empty, producing
            # a relative path instead of a full URL.  Ensure it's absolute.
            if not signed_url.startswith("http"):
                signed_url = f"{self.supabase_url}/storage/v1/{signed_url.lstrip('/')}"

            return storage_path, signed_url

        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to generate signed upload URL: {str(e)}"
            )

    def get_file_info(self, storage_path: str) -> dict:
        """
        Get file info from Supabase storage.

        Returns file metadata including size.
        """
        try:
            directory_path = '/'.join(storage_path.split('/')[:-1])
            filename = storage_path.split('/')[-1]

            # Use the ``search`` option to filter by filename so we are
            # not limited by the default 100-item page size.  Without
            # this, directories with >100 files can cause false "not
            # found" errors.
            listed = self.supabase.storage.from_(self.bucket_name).list(
                path=directory_path,
                options={"search": filename, "limit": 100},
            )
            if not isinstance(listed, list):
                raise HTTPException(
                    status_code=500,
                    detail=f"Unexpected storage list response type: {type(listed).__name__}"
                )

            for file_info in listed:
                if file_info.get('name') == filename:
                    metadata = file_info.get('metadata') or {}
                    return {
                        'size': metadata.get('size', 0) or 0,
                        'mimetype': metadata.get('mimetype', 'application/octet-stream'),
                        'created_at': file_info.get('created_at', ''),
                    }

            raise HTTPException(status_code=404, detail="File not found in storage")

        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to get file info: {str(e)}"
            )

    async def upload_file(
        self,
        file: UploadFile,
        file_type: str,
        organization_id: str,
        agent_key: Optional[str] = None
    ) -> FileUploadResponse:
        """Upload a file to Supabase storage."""
        try:
            # Validate file
            if not file.filename:
                raise HTTPException(status_code=400, detail="Filename is required")

            # Generate storage path
            storage_path = self._generate_file_path(file_type, organization_id, file.filename, agent_key)

            # Read file contents
            file_contents = await file.read()
            file_size = len(file_contents)

            # Detect content type
            content_type = file.content_type or mimetypes.guess_type(file.filename)[0] or "application/octet-stream"

            # Upload to Supabase
            result = self.supabase.storage.from_(self.bucket_name).upload(
                path=storage_path,
                file=file_contents,
                file_options={
                    "content-type": content_type,
                    "cache-control": "3600",
                    "upsert": "true"
                }
            )
            
            if hasattr(result, 'error') and result.error:
                raise HTTPException(status_code=500, detail=f"Upload failed: {result.error}")
            
            # Get public URL
            public_url_response = self.supabase.storage.from_(self.bucket_name).get_public_url(storage_path)
            
            return FileUploadResponse(
                url=public_url_response,
                storagePath=storage_path,
                fileSize=file_size,
                contentType=content_type
            )
            
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")

    def _upload_typed_bytes(
        self,
        file_bytes: bytes,
        *,
        file_type: str,
        organization_id: str,
        filename: str,
        agent_key: Optional[str] = None,
        content_type: Optional[str] = None,
        ) -> tuple[str, int, str]:
        """Upload raw bytes to Supabase storage and return the stored path."""
        try:
            storage_path = self._generate_file_path(file_type, organization_id, filename, agent_key)
            resolved_content_type = (
                content_type
                or mimetypes.guess_type(filename)[0]
                or "application/octet-stream"
            )

            result = self.supabase.storage.from_(self.bucket_name).upload(
                path=storage_path,
                file=file_bytes,
                file_options={
                    "content-type": resolved_content_type,
                    "cache-control": "3600",
                    "upsert": "true",
                },
            )

            if hasattr(result, "error") and result.error:
                raise HTTPException(status_code=500, detail=f"Upload failed: {result.error}")

            return storage_path, len(file_bytes), resolved_content_type
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")

    def promote_file(
        self,
        source_storage_path: str,
        *,
        destination_file_type: str,
        organization_id: str,
        filename: str,
    ) -> tuple[str, int, str]:
        """Copy an existing storage object into a permanent destination path."""
        file_bytes = self.download_file(source_storage_path)
        return self._upload_typed_bytes(
            file_bytes,
            file_type=destination_file_type,
            organization_id=organization_id,
            filename=filename,
        )

    async def upload_bytes(
        self,
        bucket: str,
        file_path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        upsert: bool = True,
        cache_control: str = "3600",
    ) -> str:
        """Upload raw bytes directly to storage and return the public URL."""
        upload_headers = {
            "Authorization": f"Bearer {self.supabase_key}",
            "Content-Type": content_type,
            "cache-control": cache_control,
        }
        if upsert:
            upload_headers["x-upsert"] = "true"

        upload_url = f"{self.supabase_url}/storage/v1/object/{bucket}/{file_path.lstrip('/')}"

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    upload_url,
                    content=data,
                    headers=upload_headers,
                    timeout=120.0,
                )

            if response.status_code not in (200, 201):
                raise HTTPException(
                    status_code=500,
                    detail=f"Upload failed: {response.status_code} {response.text}",
                )

            return self.build_public_url(storage_path=file_path, bucket_name=bucket)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Upload bytes failed: {str(e)}")
    
    async def delete_file(self, storage_path: str) -> FileDeleteResponse:
        """Delete a file from Supabase storage."""
        try:
            result = self.supabase.storage.from_(self.bucket_name).remove([storage_path])
            
            if hasattr(result, 'error') and result.error:
                raise HTTPException(status_code=500, detail=f"Delete failed: {result.error}")
            
            return FileDeleteResponse(
                message="File deleted successfully",
                storagePath=storage_path
            )
            
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Delete failed: {str(e)}")

    def _list_storage_paths_recursive(self, prefix: str) -> list[str]:
        """List all object paths below a Supabase Storage prefix."""
        normalized_prefix = prefix.strip("/")
        storage_api = self.supabase.storage.from_(self.bucket_name)
        discovered: list[str] = []
        stack = [normalized_prefix]

        while stack:
            current_prefix = stack.pop()
            offset = 0
            while True:
                listed = storage_api.list(
                    path=current_prefix,
                    options={"limit": 1000, "offset": offset},
                )

                if hasattr(listed, "error") and listed.error:
                    raise RuntimeError(f"Storage list failed for {current_prefix}: {listed.error}")
                if not isinstance(listed, list):
                    raise RuntimeError(
                        f"Unexpected storage list response type for {current_prefix}: {type(listed).__name__}"
                    )
                if not listed:
                    break

                for item in listed:
                    if not isinstance(item, dict):
                        continue
                    name = item.get("name")
                    if not name:
                        continue
                    item_path = f"{current_prefix}/{name}" if current_prefix else name
                    if item.get("id") is None and item.get("metadata") in (None, {}):
                        stack.append(item_path)
                    else:
                        discovered.append(item_path)

                if len(listed) < 1000:
                    break
                offset += 1000

        return discovered

    async def delete_files(
        self,
        storage_paths: Iterable[str],
        chunk_size: int = 100,
        bucket_name: Optional[str] = None,
    ) -> int:
        """Delete many storage objects, returning the number of unique requested paths."""
        unique_paths = list(dict.fromkeys(path.strip("/") for path in storage_paths if path and path.strip("/")))
        if not unique_paths:
            return 0

        storage_api = self.supabase.storage.from_(bucket_name or self.bucket_name)
        for index in range(0, len(unique_paths), chunk_size):
            chunk = unique_paths[index:index + chunk_size]
            result = storage_api.remove(chunk)
            if hasattr(result, "error") and result.error:
                raise RuntimeError(f"Storage delete failed: {result.error}")

        return len(unique_paths)

    def try_extract_path_from_url(self, url: Optional[str]) -> Optional[str]:
        """Best-effort extraction of a Supabase object path from a storage URL."""
        if not url:
            return None

        path_without_query = url.split("?", 1)[0]
        for marker in ("/storage/v1/object/public/", "/storage/v1/object/sign/"):
            if marker not in path_without_query:
                continue
            path_with_bucket = path_without_query.split(marker, 1)[1]
            path_parts = path_with_bucket.split("/", 1)
            if len(path_parts) == 2 and path_parts[1]:
                return path_parts[1].strip("/") or None

        if self.public_asset_base_url and path_without_query.startswith(f"{self.public_asset_base_url}/"):
            path_with_bucket = path_without_query[len(self.public_asset_base_url) + 1:]
            path_parts = path_with_bucket.split("/", 1)
            if len(path_parts) == 2 and path_parts[0] == self.bucket_name and path_parts[1]:
                return path_parts[1].strip("/") or None

        return None

    async def delete_organization_files(
        self,
        organization_id: str,
        explicit_paths: Optional[Iterable[str]] = None,
        explicit_paths_by_bucket: Optional[Dict[str, Iterable[str]]] = None,
    ) -> int:
        """Best-effort cleanup of storage objects tied to an organization."""
        paths: list[str] = [path for path in (explicit_paths or []) if path]
        bucketed_paths = explicit_paths_by_bucket or {}
        paths.extend(path for path in bucketed_paths.get(self.bucket_name, []) if path)

        for template in self.ORG_DELETE_PREFIX_TEMPLATES:
            prefix = template.format(organization_id=organization_id)
            try:
                paths.extend(self._list_storage_paths_recursive(prefix))
            except Exception as exc:
                logger.warning("Failed to list storage prefix %s for org %s: %s", prefix, organization_id, exc)

        unique_paths = list(dict.fromkeys(path.strip("/") for path in paths if path and path.strip("/")))
        deleted_count = 0
        for index in range(0, len(unique_paths), 100):
            chunk = unique_paths[index:index + 100]
            try:
                deleted_count += await self.delete_files(chunk)
            except Exception as exc:
                logger.warning("Failed to delete storage objects for org %s: %s", organization_id, exc)

        for bucket_name, bucket_paths in bucketed_paths.items():
            if not bucket_name or bucket_name == self.bucket_name:
                continue
            try:
                deleted_count += await self.delete_files(bucket_paths, bucket_name=bucket_name)
            except Exception as exc:
                logger.warning(
                    "Failed to delete storage objects for org %s in bucket %s: %s",
                    organization_id,
                    bucket_name,
                    exc,
                )

        return deleted_count
    
    async def delete_file_by_url(self, file_url: str) -> FileDeleteResponse:
        """Delete a file by its public URL."""
        try:
            # Extract storage path from URL
            storage_path = self._extract_path_from_url(file_url)
            return await self.delete_file(storage_path)
            
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Delete by URL failed: {str(e)}")
    
    def _extract_path_from_url(self, url: str) -> str:
        """Extract storage path from Supabase public URL."""
        try:
            # Supabase URLs format: https://{project}.supabase.co/storage/v1/object/public/{bucket}/{path}
            parts = url.split('/storage/v1/object/public/')
            if len(parts) != 2:
                raise ValueError("Invalid Supabase storage URL format")
            
            path_with_bucket = parts[1]
            # Remove bucket name from path
            path_parts = path_with_bucket.split('/', 1)
            if len(path_parts) != 2:
                raise ValueError("Cannot extract path from URL")
                
            return path_parts[1]
            
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid URL format: {str(e)}")
    
    async def get_download_url(self, storage_path: str, expires_in: int = 3600) -> StorageUrlResponse:
        """Get a signed download URL for a file."""
        try:
            # Create signed URL
            result = self.supabase.storage.from_(self.bucket_name).create_signed_url(
                path=storage_path,
                expires_in=expires_in
            )
            
            if hasattr(result, 'error') and result.error:
                raise HTTPException(status_code=404, detail=f"File not found: {result.error}")
            
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
            
            return StorageUrlResponse(
                url=result['signedURL'],
                expiresAt=expires_at
            )
            
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Failed to get download URL: {str(e)}")

    async def get_download_urls(self, storage_paths: list[str], expires_in: int = 3600) -> dict[str, str]:
        """Get signed download URLs for multiple files."""
        unique_paths = list(dict.fromkeys(path for path in storage_paths if path))
        if not unique_paths:
            return {}

        signed_urls: dict[str, str] = {}
        try:
            # Keep chunks modest so orgs with hundreds of thumbnails don't create
            # an oversized request body.
            chunk_size = 100
            storage_api = self.supabase.storage.from_(self.bucket_name)
            for index in range(0, len(unique_paths), chunk_size):
                chunk = unique_paths[index:index + chunk_size]
                result = storage_api.create_signed_urls(chunk, expires_in)
                items = result
                if isinstance(result, dict):
                    items = result.get("data") or result.get("signedUrls") or result.get("signed_urls") or []
                elif hasattr(result, "data"):
                    items = result.data

                for item in items or []:
                    if not isinstance(item, dict) or item.get("error"):
                        continue
                    path = item.get("path") or item.get("name")
                    signed_url = item.get("signedURL") or item.get("signedUrl") or item.get("signed_url")
                    if path and signed_url:
                        signed_urls[path] = signed_url
            return signed_urls
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Failed to get download URLs: {str(e)}")

    def get_public_url(self, storage_path: str) -> str:
        """
        Get the public URL for a file in Supabase storage.

        Args:
            storage_path: The path to the file in storage

        Returns:
            The public URL for the file
        """
        return self.build_public_url(storage_path=storage_path, bucket_name=self.bucket_name)

    def build_public_url(self, storage_path: str, bucket_name: Optional[str] = None) -> str:
        """
        Build the public URL for a storage object, optionally via a CDN base URL.

        `PUBLIC_ASSET_BASE_URL`, when set, should point to the path prefix before
        `/{bucket}/{storage_path}`. Example:
        `https://cdn.example.com/storage/v1/object/public`
        """
        bucket = bucket_name or self.bucket_name
        normalized_path = storage_path.lstrip("/")

        if self.public_asset_base_url:
            return f"{self.public_asset_base_url}/{bucket}/{normalized_path}"

        return self.supabase.storage.from_(bucket).get_public_url(normalized_path)

    def download_file(self, storage_path: str) -> bytes:
        """
        Download a file from Supabase storage.

        Args:
            storage_path: The path to the file in storage

        Returns:
            The file contents as bytes

        Raises:
            HTTPException: 404 if file not found, 500 on other errors
        """
        try:
            result = self.supabase.storage.from_(self.bucket_name).download(storage_path)

            if hasattr(result, 'error') and result.error:
                raise HTTPException(
                    status_code=404,
                    detail=f"File not found in storage: {storage_path}"
                )

            return result

        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to download file from storage: {str(e)}"
            )

    async def get_dom_recording_data(self, storage_path: str) -> DOMRecordingResponse:
        """Download and parse DOM recording data."""
        try:
            # Download file
            result = self.supabase.storage.from_(self.bucket_name).download(storage_path)
            
            if hasattr(result, 'error') and result.error:
                raise HTTPException(status_code=404, detail=f"DOM recording not found: {result.error}")
            
            # Parse JSON data
            try:
                dom_data = json.loads(result)
            except json.JSONDecodeError as e:
                raise HTTPException(status_code=400, detail=f"Invalid DOM recording format: {str(e)}")
            
            return DOMRecordingResponse(
                data=dom_data,
                storagePath=storage_path
            )
            
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Failed to load DOM recording: {str(e)}")
    
    async def get_storage_stats(self, organization_id: str) -> StorageStatsResponse:
        """Get storage statistics for an organization."""
        try:
            # List all files for the organization
            # Note: This is a simplified implementation - you might want to add database tracking
            result = self.supabase.storage.from_(self.bucket_name).list()
            
            if hasattr(result, 'error') and result.error:
                raise HTTPException(status_code=500, detail=f"Failed to get stats: {result.error}")
            
            # Filter files by organization_id in path and calculate stats
            org_files = [f for f in result if organization_id in f.get('name', '')]
            total_files = len(org_files)
            total_size = sum(f.get('metadata', {}).get('size', 0) for f in org_files)
            
            return StorageStatsResponse(
                totalFiles=total_files,
                totalSize=total_size,
                organizationId=organization_id
            )
            
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"Failed to get storage stats: {str(e)}")
    
    # Specific upload methods matching the frontend API
    async def upload_agent_logo(self, organization_id: str, agent_key: str, file: UploadFile) -> FileUploadResponse:
        """Upload agent logo."""
        return await self.upload_file(file, "agent_logo", organization_id, agent_key)
    
    async def upload_agent_icon(self, organization_id: str, agent_key: str, file: UploadFile) -> FileUploadResponse:
        """Upload agent icon."""
        return await self.upload_file(file, "agent_icon", organization_id, agent_key)
    
    async def upload_walkthrough_video(self, organization_id: str, file: UploadFile) -> FileUploadResponse:
        """Upload walkthrough video."""
        return await self.upload_file(file, "walkthrough_video", organization_id)
    
    async def upload_organization_logo(self, organization_id: str, file: UploadFile) -> FileUploadResponse:
        """Upload organization logo."""
        return await self.upload_file(file, "organization_logo", organization_id)


class LazyStorageService:
    """Instantiate StorageService only when first used."""

    def __init__(self):
        self._instance: Optional[StorageService] = None

    def _get_instance(self) -> StorageService:
        if self._instance is None:
            self._instance = StorageService()
        return self._instance

    def __getattr__(self, name: str):
        return getattr(self._get_instance(), name)


# Global service proxy
storage_service = LazyStorageService()
