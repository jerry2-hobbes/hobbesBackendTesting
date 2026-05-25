import asyncio
import gzip
import json
import logging
from typing import Dict, Any, Optional
from concurrent.futures import ThreadPoolExecutor
import requests
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

class StorageUtils:
    """Handles file downloads from URLs (Storage disabled)"""
    
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=4)
        print("WARNING: Storage disabled. Only URL downloads supported.")
    
    async def download_from_storage(self, storage_path: str) -> bytes:
        """Stub: Raises error since Storage is disabled."""
        raise ValueError(f"Storage disabled. Cannot download: {storage_path}")
    
    async def download_from_url(self, url: str) -> bytes:
        """Download file from URL"""
        return await asyncio.get_event_loop().run_in_executor(
            self.executor,
            self._download_url_sync,
            url
        )
    
    def _download_url_sync(self, url: str) -> bytes:
        """Synchronous download from URL"""
        try:
            logger.info(f"Downloading from URL: {url}")
            response = requests.get(url, timeout=300)  # 5 minute timeout
            response.raise_for_status()
            
            logger.info(f"Downloaded {len(response.content)} bytes from URL")
            return response.content
            
        except Exception as e:
            logger.error(f"Error downloading from URL: {e}")
            raise
    
    async def download_and_decompress(self, storage_path: str) -> Dict[str, Any]:
        """Stub: Raises error since Storage is disabled."""
        raise ValueError(f"Storage disabled. Cannot download: {storage_path}")
    
    async def download_and_decompress_from_url(self, url: str) -> Dict[str, Any]:
        """Download and decompress gzipped JSON file from URL"""
        return await asyncio.get_event_loop().run_in_executor(
            self.executor,
            self._download_and_decompress_url_sync,
            url
        )
    
    def _download_and_decompress_url_sync(self, url: str) -> Dict[str, Any]:
        """Synchronous download and decompression from URL"""
        try:
            # Download data
            data = self._download_url_sync(url)
            
            # Try to decompress if it's gzipped, otherwise treat as regular JSON
            try:
                logger.info(f"Attempting to decompress {len(data)} bytes from URL")
                decompressed_data = gzip.decompress(data)
                logger.info(f"Successfully decompressed to {len(decompressed_data)} bytes")
                json_data = json.loads(decompressed_data.decode('utf-8'))
            except gzip.BadGzipFile:
                # File is not gzipped, treat as regular JSON
                logger.info(f"File from URL is not gzipped, parsing as regular JSON ({len(data)} bytes)")
                json_data = json.loads(data.decode('utf-8'))
            
            logger.info(f"Parsed JSON data with {len(str(json_data))} characters")
            return json_data
            
        except Exception as e:
            logger.error(f"Error downloading and decompressing from URL: {e}")
            raise
    
    def get_storage_path_from_url(self, url: str) -> str:
        """Extract path from URL"""
        try:
            parsed_url = urlparse(url)
            return parsed_url.path.lstrip('/')
        except Exception as e:
            logger.error(f"Error extracting path from URL: {e}")
            return url
    
    async def get_file_metadata(self, storage_path: str) -> Dict[str, Any]:
        """Stub: Raises error since Storage is disabled."""
        raise ValueError(f"Storage disabled. Cannot get metadata for: {storage_path}")
    
    async def file_exists(self, storage_path: str) -> bool:
        """Stub: Returns False since Storage is disabled."""
        return False
    
    async def get_download_url(self, storage_path: str, expiration_minutes: int = 60) -> str:
        """Stub: Raises error since Storage is disabled."""
        raise ValueError(f"Storage disabled. Cannot generate URL for: {storage_path}")
    
    def determine_download_method(self, file_path: str) -> str:
        """Determine download method - only URLs are supported now"""
        if file_path.startswith('http'):
            return 'url'
        else:
            raise ValueError(f"Only HTTP/HTTPS URLs supported. Storage disabled: {file_path}")
    
    async def download_file_auto(self, file_path: str) -> bytes:
        """Automatically download file - only URLs supported"""
        method = self.determine_download_method(file_path)
        return await self.download_from_url(file_path)
    
    async def download_compressed_file_auto(self, file_path: str) -> Dict[str, Any]:
        """Automatically download and decompress file - only URLs supported"""
        method = self.determine_download_method(file_path)
        return await self.download_and_decompress_from_url(file_path)