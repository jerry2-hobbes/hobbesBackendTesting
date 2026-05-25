"""
Storage service for Supabase Storage operations.
"""

import os
import uuid
import wave
from io import BytesIO
from typing import Optional, Dict, Any, Tuple
from fastapi import UploadFile, HTTPException
import httpx
from datetime import datetime, timezone
import logging

logger = logging.getLogger(__name__)

# Audio format constants
AUDIO_FORMAT_WAV = "wav"
AUDIO_FORMAT_MP3 = "mp3"
DEFAULT_MP3_BITRATE = "64k"  # Good quality for speech, ~0.48 MB/minute


class SupabaseStorageService:
    """Service for Supabase Storage operations."""
    
    def __init__(self):
        self.supabase_url = os.getenv("SUPABASE_URL")
        self.supabase_anon_key = os.getenv("SUPABASE_ANON_KEY")
        self.supabase_service_key = os.getenv("SUPABASE_SERVICE_KEY")
        self.supabase_bucket = os.getenv("SUPABASE_STORAGE_BUCKET")
        
        if not all([self.supabase_url, self.supabase_anon_key]):
            raise ValueError("Supabase configuration missing")
        
        self.storage_url = f"{self.supabase_url}/storage/v1"
        self.headers = {
            "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}",
            "Content-Type": "application/json"
        }
    
    async def upload_file(
        self, 
        bucket: str, 
        file_path: str, 
        file: UploadFile,
        upsert: bool = True
    ) -> str:
        """Upload file to Supabase Storage."""
        try:
            # Read file content
            file_content = await file.read()
            
            # Reset file pointer for potential reuse
            await file.seek(0)
            
            # Prepare upload headers
            upload_headers = {
                "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}",
                "Content-Type": file.content_type or "application/octet-stream"
            }
            if upsert:
                upload_headers["x-upsert"] = "true"
            
            # Upload URL
            upload_url = f"{self.storage_url}/object/{self.supabase_bucket}/{bucket}/{file_path}"
            
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    upload_url,
                    content=file_content,
                    headers=upload_headers,
                    timeout=30.0
                )
                
                if response.status_code not in [200, 201]:
                    raise HTTPException(
                        status_code=response.status_code,
                        detail=f"Failed to upload file: {response.text}"
                    )
            
            # Return public URL
            return f"{self.supabase_url}/storage/v1/object/public/{self.supabase_bucket}/{bucket}/{file_path}"
            
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"File upload failed: {str(e)}")
    
    async def upload_bytes(
        self,
        bucket: str,
        file_path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        upsert: bool = True
    ) -> str:
        """
        Upload raw bytes to Supabase Storage.

        Args:
            bucket: Storage bucket name
            file_path: Path within the bucket
            data: Raw bytes to upload
            content_type: MIME type of the content
            upsert: Whether to overwrite existing file

        Returns:
            Public URL of uploaded file
        """
        try:
            upload_headers = {
                "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}",
                "Content-Type": content_type
            }
            if upsert:
                upload_headers["x-upsert"] = "true"

            upload_url = f"{self.storage_url}/object/{bucket}/{file_path}"

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    upload_url,
                    content=data,
                    headers=upload_headers,
                    timeout=60.0
                )

                if response.status_code not in [200, 201]:
                    raise Exception(f"Upload failed: {response.status_code} - {response.text}")

            return f"{self.supabase_url}/storage/v1/object/public/{bucket}/{file_path}"

        except Exception as e:
            logger.error(f"Failed to upload bytes to {bucket}/{file_path}: {e}")
            raise

    async def get_signed_url(
        self,
        bucket: str,
        file_path: str,
        expires_in: int = 3600
    ) -> str:
        """
        Get a signed URL for a file (for private buckets).

        Args:
            bucket: Storage bucket name
            file_path: Path within the bucket
            expires_in: URL validity in seconds

        Returns:
            Signed URL
        """
        try:
            sign_url = f"{self.storage_url}/object/sign/{bucket}/{file_path}"

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    sign_url,
                    headers=self.headers,
                    json={"expiresIn": expires_in},
                    timeout=30.0
                )

                if response.status_code != 200:
                    # Fall back to public URL if signing fails
                    logger.warning(f"Could not sign URL, returning public URL: {response.text}")
                    return f"{self.supabase_url}/storage/v1/object/public/{bucket}/{file_path}"

                data = response.json()
                return f"{self.supabase_url}/storage/v1{data.get('signedURL', '')}"

        except Exception as e:
            logger.error(f"Failed to get signed URL: {e}")
            # Fall back to public URL
            return f"{self.supabase_url}/storage/v1/object/public/{bucket}/{file_path}"

    async def delete_file(self, bucket: str, file_path: str) -> bool:
        """Delete file from Supabase Storage."""
        try:
            delete_url = f"{self.storage_url}/object/{bucket}/{file_path}"
            
            async with httpx.AsyncClient() as client:
                response = await client.delete(
                    delete_url,
                    headers=self.headers,
                    timeout=30.0
                )
                
                return response.status_code in [200, 204]
                
        except Exception as e:
            print(f"Error deleting file: {e}")
            return False
    
    async def get_file_url(self, bucket: str, file_path: str) -> str:
        """Get public URL for file."""
        return f"{self.supabase_url}/storage/v1/object/public/{bucket}/{file_path}"
    
    async def upload_profile_picture(self, user_id: str, file: UploadFile) -> str:
        """Upload user profile picture."""
        # Generate unique filename
        file_extension = file.filename.split('.')[-1] if file.filename else 'jpg'
        timestamp = int(datetime.now(timezone.utc).timestamp())
        file_name = f"{user_id}_{timestamp}.{file_extension}"
        file_path = f"profile_pictures/{file_name}"
        
        return await self.upload_file("avatars", file_path, file)
    
    async def upload_organization_logo(self, organization_id: str, file: UploadFile) -> str:
        """Upload organization logo."""
        file_extension = file.filename.split('.')[-1] if file.filename else 'png'
        timestamp = int(datetime.now(timezone.utc).timestamp())
        file_name = f"{organization_id}_{timestamp}.{file_extension}"
        file_path = f"organization_logos/{file_name}"
        
        return await self.upload_file("public", file_path, file)
    
    async def upload_agent_logo(self, organization_id: str, agent_key: str, file: UploadFile) -> str:
        """Upload agent logo."""
        file_extension = file.filename.split('.')[-1] if file.filename else 'png'
        timestamp = int(datetime.now(timezone.utc).timestamp())
        file_name = f"{agent_key}_{timestamp}_{file.filename}"
        file_path = f"agent_logos/{organization_id}/{file_name}"
        
        return await self.upload_file("public", file_path, file)
    
    async def upload_agent_icon(self, organization_id: str, agent_key: str, file: UploadFile) -> str:
        """Upload agent icon."""
        file_extension = file.filename.split('.')[-1] if file.filename else 'png'
        timestamp = int(datetime.now(timezone.utc).timestamp())
        file_name = f"{agent_key}_{timestamp}_{file.filename}"
        file_path = f"agent_icons/{organization_id}/{file_name}"
        
        return await self.upload_file("public", file_path, file)
    
    async def upload_walkthrough_video(self, organization_id: str, file: UploadFile) -> Dict[str, str]:
        """Upload walkthrough video."""
        file_extension = file.filename.split('.')[-1] if file.filename else 'mp4'
        timestamp = int(datetime.now(timezone.utc).timestamp())
        file_name = f"{timestamp}_{file.filename}"
        file_path = f"walkthroughs/{organization_id}/{file_name}"
        
        download_url = await self.upload_file("videos", file_path, file)
        
        return {
            "downloadURL": download_url,
            "storagePath": file_path
        }
    
    async def delete_organization_logo(self, logo_url: str) -> bool:
        """Delete organization logo by URL."""
        try:
            # Extract file path from URL
            if "/storage/v1/object/public/" in logo_url:
                # Extract bucket and path from URL
                parts = logo_url.split("/storage/v1/object/public/")[1].split("/", 1)
                if len(parts) == 2:
                    bucket, file_path = parts
                    return await self.delete_file(bucket, file_path)
            return False
        except Exception:
            return False
    
    async def delete_walkthrough_video(self, storage_path: str) -> bool:
        """Delete walkthrough video by storage path."""
        return await self.delete_file("videos", storage_path)

    def _convert_pcm_to_mp3(
        self,
        audio_data: bytes,
        sample_rate: int,
        num_channels: int,
        bitrate: str = DEFAULT_MP3_BITRATE
    ) -> bytes:
        """
        Convert raw PCM audio data to MP3 format using pydub.

        Args:
            audio_data: Raw PCM 16-bit audio bytes
            sample_rate: Audio sample rate (e.g., 24000)
            num_channels: Number of audio channels (1 for mono)
            bitrate: MP3 bitrate (e.g., "64k", "128k")

        Returns:
            MP3 encoded audio bytes
        """
        from pydub import AudioSegment

        # Create AudioSegment from raw PCM data
        audio_segment = AudioSegment(
            data=audio_data,
            sample_width=2,  # 16-bit = 2 bytes
            frame_rate=sample_rate,
            channels=num_channels
        )

        # Export to MP3
        mp3_buffer = BytesIO()
        audio_segment.export(
            mp3_buffer,
            format="mp3",
            bitrate=bitrate,
            parameters=["-q:a", "2"]  # High quality VBR
        )

        mp3_buffer.seek(0)
        return mp3_buffer.getvalue()

    async def upload_audio_recording(
        self,
        session_id: str,
        organization_id: str,
        audio_data: bytes,
        sample_rate: int,
        num_channels: int,
        format: str = AUDIO_FORMAT_MP3,
        mp3_bitrate: str = DEFAULT_MP3_BITRATE
    ) -> Tuple[str, int]:
        """
        Upload audio recording to Supabase Storage.

        Args:
            session_id: Session recording ID
            organization_id: Organization ID for directory structure
            audio_data: Raw audio bytes (PCM 16-bit)
            sample_rate: Audio sample rate (e.g., 24000)
            num_channels: Number of audio channels (1 for mono, 2 for stereo)
            format: Audio format ('mp3' or 'wav'), defaults to 'mp3' for compression
            mp3_bitrate: Bitrate for MP3 encoding (e.g., "64k", "128k")

        Returns:
            Tuple of (public_url, file_size_bytes)
        """
        try:
            original_size = len(audio_data)

            if format == AUDIO_FORMAT_MP3:
                # Convert PCM to MP3 for ~90% file size reduction
                audio_content = self._convert_pcm_to_mp3(
                    audio_data=audio_data,
                    sample_rate=sample_rate,
                    num_channels=num_channels,
                    bitrate=mp3_bitrate
                )
                content_type = "audio/mpeg"
                compression_ratio = original_size / len(audio_content) if audio_content else 0
                logger.info(
                    f"[AUDIO_COMPRESS] Converted to MP3: {original_size} -> {len(audio_content)} bytes "
                    f"({compression_ratio:.1f}x compression)"
                )
            else:
                # Create WAV file in memory (uncompressed)
                wav_buffer = BytesIO()
                with wave.open(wav_buffer, 'wb') as wf:
                    wf.setnchannels(num_channels)
                    wf.setsampwidth(2)  # 16-bit audio
                    wf.setframerate(sample_rate)
                    wf.writeframes(audio_data)
                wav_buffer.seek(0)
                audio_content = wav_buffer.getvalue()
                content_type = "audio/wav"

            file_size = len(audio_content)

            # Generate session-based path: {org_id}/{year}/{month}/{day}/{session_id}/recording.{format}
            now = datetime.now(timezone.utc)
            year = now.strftime("%Y")
            month = now.strftime("%m")
            day = now.strftime("%d")
            file_path = f"{organization_id}/{year}/{month}/{day}/{session_id}/recording.{format}"

            # Prepare upload headers
            upload_headers = {
                "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}",
                "Content-Type": content_type,
                "x-upsert": "true"
            }

            # Upload URL (using 'audio-recordings' bucket)
            upload_url = f"{self.storage_url}/object/audio-recordings/{file_path}"

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    upload_url,
                    content=audio_content,
                    headers=upload_headers,
                    timeout=60.0  # Longer timeout for audio files
                )

                if response.status_code not in [200, 201]:
                    raise HTTPException(
                        status_code=response.status_code,
                        detail=f"Failed to upload audio: {response.text}"
                    )

            # Return public URL
            public_url = f"{self.supabase_url}/storage/v1/object/public/audio-recordings/{file_path}"

            logger.info(f"Uploaded audio recording for session {session_id}: {public_url} ({file_size} bytes)")
            return public_url, file_size

        except Exception as e:
            logger.error(f"Failed to upload audio for session {session_id}: {e}")
            raise HTTPException(status_code=500, detail=f"Audio upload failed: {str(e)}")

    async def upload_audio_chunk(
        self,
        session_id: str,
        organization_id: str,
        chunk_sequence: int,
        audio_data: bytes,
        sample_rate: int,
        num_channels: int,
        format: str = "wav"
    ) -> Tuple[str, int]:
        """
        Upload audio chunk to Supabase Storage (for incremental recording).

        Args:
            session_id: Session recording ID
            organization_id: Organization ID for directory structure
            chunk_sequence: Chunk sequence number (0, 1, 2, ...)
            audio_data: Raw audio bytes (PCM 16-bit)
            sample_rate: Audio sample rate (e.g., 24000)
            num_channels: Number of audio channels (1 for mono, 2 for stereo)
            format: Audio format ('wav')

        Returns:
            Tuple of (public_url, file_size_bytes)
        """
        try:
            # Create WAV file in memory
            wav_buffer = BytesIO()
            with wave.open(wav_buffer, 'wb') as wf:
                wf.setnchannels(num_channels)
                wf.setsampwidth(2)  # 16-bit audio
                wf.setframerate(sample_rate)
                wf.writeframes(audio_data)

            wav_buffer.seek(0)
            wav_content = wav_buffer.getvalue()
            file_size = len(wav_content)

            # Generate chunk path: {org_id}/{year}/{month}/{day}/{session_id}/chunks/{seq:03d}.wav
            now = datetime.now(timezone.utc)
            year = now.strftime("%Y")
            month = now.strftime("%m")
            day = now.strftime("%d")
            file_path = f"{organization_id}/{year}/{month}/{day}/{session_id}/chunks/{chunk_sequence:03d}.{format}"

            # Prepare upload headers
            upload_headers = {
                "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}",
                "Content-Type": f"audio/{format}",
                "x-upsert": "true"
            }

            # Upload URL (using 'audio-recordings' bucket)
            upload_url = f"{self.storage_url}/object/audio-recordings/{file_path}"

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    upload_url,
                    content=wav_content,
                    headers=upload_headers,
                    timeout=60.0  # Longer timeout for audio files
                )

                if response.status_code not in [200, 201]:
                    raise HTTPException(
                        status_code=response.status_code,
                        detail=f"Failed to upload chunk: {response.text}"
                    )

            # Return public URL
            public_url = f"{self.supabase_url}/storage/v1/object/public/audio-recordings/{file_path}"

            logger.debug(f"Uploaded audio chunk {chunk_sequence} for session {session_id}: {public_url} ({file_size} bytes)")
            return public_url, file_size

        except Exception as e:
            logger.error(f"Failed to upload chunk {chunk_sequence} for session {session_id}: {e}")
            raise HTTPException(status_code=500, detail=f"Chunk upload failed: {str(e)}")

    async def delete_audio_chunks(self, chunk_urls: list[str]) -> int:
        """
        Delete audio chunk files from Supabase Storage.

        Args:
            chunk_urls: List of public chunk URLs to delete

        Returns:
            Number of successfully deleted chunks
        """
        deleted_count = 0

        for chunk_url in chunk_urls:
            try:
                # Extract file path from URL
                # Format: https://.../storage/v1/object/public/audio-recordings/{path}
                if "/storage/v1/object/public/audio-recordings/" in chunk_url:
                    file_path = chunk_url.split("/storage/v1/object/public/audio-recordings/")[1]

                    # Use individual file delete endpoint (simpler and more reliable)
                    delete_url = f"{self.storage_url}/object/audio-recordings/{file_path}"

                    # Prepare delete headers
                    delete_headers = {
                        "Authorization": f"Bearer {self.supabase_service_key or self.supabase_anon_key}"
                    }

                    async with httpx.AsyncClient() as client:
                        response = await client.request(
                            "DELETE",
                            delete_url,
                            headers=delete_headers,
                            timeout=30.0
                        )

                        if response.status_code in [200, 204]:
                            deleted_count += 1
                            logger.debug(f"Deleted audio chunk: {file_path}")
                        else:
                            logger.warning(f"Failed to delete chunk {file_path}: HTTP {response.status_code}, Response: {response.text}")
            except Exception as e:
                logger.error(f"Error deleting chunk {chunk_url}: {e}")

        logger.info(f"Deleted {deleted_count}/{len(chunk_urls)} audio chunks")
        return deleted_count


class LazySupabaseStorageService:
    """Instantiate SupabaseStorageService only when first used."""

    def __init__(self):
        self._instance: Optional[SupabaseStorageService] = None

    def _get_instance(self) -> SupabaseStorageService:
        if self._instance is None:
            self._instance = SupabaseStorageService()
        return self._instance

    def __getattr__(self, name: str):
        return getattr(self._get_instance(), name)


# Global instance proxy
storage_service = LazySupabaseStorageService()
