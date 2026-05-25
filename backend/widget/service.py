"""
Widget service that provides widget configuration operations.
This service replicates the logic of getWidgetConfig.ts by using Psotgres.
"""

from typing import Dict, Any, Optional
from common.uuid_utils import UUIDUtils
from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.theme_repository import ThemeRepository


class WidgetService:
    """Service for widget operations."""

    async def get_widget_asset(self, asset_name: str):
        """
        Serve widget static assets.
        
        This method serves static assets for the widget from a local assets directory.
        
        Args:
            asset_name: Name of the asset file
            
        Returns:
            FileResponse: The asset file
            
        Raises:
            FileNotFoundError: If asset not found
        """
        import os
        from pathlib import Path
        from fastapi.responses import FileResponse
        
        # Define the assets directory (relative to this service file)
        service_dir = Path(__file__).parent
        assets_dir = service_dir / "assets"
        
        # Define asset mappings
        asset_mappings = {
            "favicon.png": "Favicon.png",
            "hobbes-logo.png": "HobbesLogo.png",
            # Add more assets as needed
        }
        
        # Get the actual filename
        actual_filename = asset_mappings.get(asset_name, asset_name)
        asset_path = assets_dir / actual_filename
        
        # Check if asset exists
        if not asset_path.exists():
            raise FileNotFoundError(f"Asset not found: {asset_name}")
        
        # Determine media type based on file extension
        media_types = {
            ".png": "image/png",
            ".jpg": "image/jpeg", 
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon"
        }
        
        file_extension = asset_path.suffix.lower()
        media_type = media_types.get(file_extension, "application/octet-stream")
        
        return FileResponse(
            path=str(asset_path),
            media_type=media_type,
            filename=asset_name
        )

# Create a singleton instance
widget_service = WidgetService()
