"""
Test script to upload rrweb recordings using the existing API endpoint.

This script can:
1. Download files from Google Drive (using gdrive folder ID)
2. Upload local JSON files from a folder
3. Calls /api/dom-recording/upload-and-analyze which handles the full pipeline

Prerequisites:
- For Google Drive: Install Google Drive desktop app and sync your folder
  OR use rclone to download files first
"""

import asyncio
import json
import argparse
import httpx
from pathlib import Path
from uuid import uuid4
import logging
import os
import tempfile

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def download_from_gdrive_folder(gdrive_path: str, output_dir: Path) -> Path:
    """
    Download files from Google Drive folder.

    Options:
    1. If gdrive_path is a local path (Google Drive desktop synced folder), just use it
    2. If using rclone, download files first

    Args:
        gdrive_path: Path to Google Drive folder (local synced or rclone remote path)
        output_dir: Where to download files (if needed)

    Returns:
        Path to folder containing JSON files
    """
    # Check if it's a local path (Google Drive Desktop app)
    local_path = Path(gdrive_path)
    if local_path.exists() and local_path.is_dir():
        logger.info(f"Using local Google Drive folder: {local_path}")
        return local_path

    # Check if it's an rclone path (format: "remote:path/to/folder")
    if ":" in gdrive_path:
        logger.info(f"Downloading from rclone remote: {gdrive_path}")
        output_dir.mkdir(parents=True, exist_ok=True)

        # Use rclone to download
        import subprocess
        result = subprocess.run(
            ["rclone", "copy", gdrive_path, str(output_dir), "--progress"],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            raise RuntimeError(f"rclone failed: {result.stderr}")

        logger.info(f"Downloaded files to: {output_dir}")
        return output_dir

    raise ValueError(
        f"Invalid gdrive_path: {gdrive_path}\n"
        "Use either:\n"
        "  - Local path to synced Google Drive folder: /Users/you/Google Drive/recordings\n"
        "  - rclone remote path: gdrive:recordings"
    )


async def upload_recording(
    file_path: Path,
    api_url: str,
    org_id: str,
    display_id: str = "default",
    user_id: str = None
):
    """Upload a single rrweb recording to the API."""
    try:
        # Read the file
        with open(file_path, 'r') as f:
            events_data = json.load(f)

        # Extract metadata if available
        metadata = {}
        if isinstance(events_data, dict):
            metadata = events_data.get('metadata', {})
            # If the file has metadata, use events from it
            if 'events' in events_data:
                events_json = events_data
            else:
                events_json = {'events': events_data, 'metadata': metadata}
        else:
            # It's just an array of events
            events_json = {'events': events_data, 'metadata': {}}

        # Generate a session ID
        session_id = str(uuid4())

        # Use user_id from metadata if not provided
        if not user_id and 'userId' in metadata:
            user_id = metadata.get('userId')

        # Use user_id from metadata.person_uuid if available
        if not user_id and 'person_uuid' in metadata:
            user_id = metadata.get('person_uuid')

        logger.info(f"Uploading {file_path.name} as session {session_id}")

        # Create the multipart form data
        files = {
            'events': (file_path.name, json.dumps(events_json), 'application/json')
        }

        data = {
            'session_id': session_id,
            'client_key': org_id,
            'display_id': display_id,
        }

        if user_id:
            data['user_id'] = user_id

        # Make the API call
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                f"{api_url}/api/dom-recording/upload-and-analyze",
                files=files,
                data=data
            )

            response.raise_for_status()
            result = response.json()

            logger.info(f"✓ Uploaded {file_path.name}: {result}")
            return True, result

    except httpx.HTTPStatusError as e:
        logger.error(f"✗ HTTP error uploading {file_path.name}: {e.response.status_code} - {e.response.text}")
        return False, str(e)
    except Exception as e:
        logger.error(f"✗ Error uploading {file_path.name}: {e}", exc_info=True)
        return False, str(e)


async def upload_folder(
    folder_path: Path,
    api_url: str,
    org_id: str,
    display_id: str = "default",
    user_id: str = None,
    max_files: int = None
):
    """Upload all JSON files in a folder."""
    json_files = list(folder_path.glob('*.json'))

    # Skip metadata.json files
    json_files = [f for f in json_files if f.name != 'metadata.json']

    if max_files:
        json_files = json_files[:max_files]

    logger.info(f"Found {len(json_files)} JSON files in {folder_path}")

    success_count = 0
    fail_count = 0

    for json_file in json_files:
        success, result = await upload_recording(
            json_file,
            api_url,
            org_id,
            display_id,
            user_id
        )

        if success:
            success_count += 1
        else:
            fail_count += 1

        # Small delay to avoid overwhelming the server
        await asyncio.sleep(0.5)

    logger.info(f"\n{'='*60}")
    logger.info(f"Upload complete:")
    logger.info(f"  ✓ Success: {success_count}")
    logger.info(f"  ✗ Failed: {fail_count}")
    logger.info(f"{'='*60}")


async def main():
    parser = argparse.ArgumentParser(
        description='Upload rrweb recordings from local folder or Google Drive'
    )
    parser.add_argument(
        '--folder',
        help='Path to local folder containing rrweb JSON files, OR Google Drive synced folder, OR rclone remote path (e.g., gdrive:recordings)'
    )
    parser.add_argument(
        '--gdrive',
        help='Google Drive folder path (deprecated, use --folder instead)'
    )
    parser.add_argument(
        '--api-url',
        default='http://localhost:8000',
        help='API base URL (default: http://localhost:8000)'
    )
    parser.add_argument(
        '--org-id',
        required=True,
        help='Organization ID (client_key)'
    )
    parser.add_argument(
        '--display-id',
        default='default',
        help='Display ID (default: "default")'
    )
    parser.add_argument(
        '--user-id',
        help='User ID (optional, will use metadata.userId if not provided)'
    )
    parser.add_argument(
        '--max-files',
        type=int,
        help='Maximum number of files to upload (for testing)'
    )

    args = parser.parse_args()

    # Support both --folder and --gdrive flags
    source_path = args.folder or args.gdrive
    if not source_path:
        parser.error("Either --folder or --gdrive is required")

    # Handle Google Drive downloads if needed
    temp_dir = None
    try:
        if args.gdrive or (":" in source_path and not Path(source_path).exists()):
            # Download from Google Drive using rclone
            temp_dir = Path(tempfile.mkdtemp(prefix="rrweb_upload_"))
            folder_path = download_from_gdrive_folder(source_path, temp_dir)
        else:
            # Use local folder
            folder_path = Path(source_path)
            if not folder_path.exists():
                logger.error(f"Folder not found: {folder_path}")
                return

        await upload_folder(
            folder_path,
            args.api_url,
            args.org_id,
            args.display_id,
            args.user_id,
            args.max_files
        )

    finally:
        # Clean up temp directory if we created one
        if temp_dir and temp_dir.exists():
            import shutil
            shutil.rmtree(temp_dir)
            logger.info(f"Cleaned up temp directory: {temp_dir}")


if __name__ == "__main__":
    asyncio.run(main())
