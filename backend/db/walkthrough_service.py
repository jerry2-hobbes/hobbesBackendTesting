"""
Walkthrough service that provides walkthrough-related operations.
"""

import asyncio
import uuid
from typing import Dict, Any, Optional, List
from .database_service import database_service
from .repositories.walkthrough_repository import WalkthroughRepository
from .repositories.organization_repository import OrganizationRepository
from .postgres.postgres_session import get_postgres_session

class WalkthroughService:
    """Service for walkthrough operations."""
    
    @staticmethod
    async def get_walkthrough_status(walkthrough_id: str) -> Optional[Dict[str, Any]]:
        """Get the current status of a walkthrough."""
        try:
            walkthrough = await database_service.get_walkthrough_by_id(walkthrough_id)
            if not walkthrough:
                return None
                
            return {
                "id": walkthrough_id,
                "status": walkthrough.get("status"),
                "context": walkthrough.get("context"),
                "error": walkthrough.get("error"),
                "updated_at": walkthrough.get("updated_at")
            }
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughStatusError",
                f"Failed to get walkthrough status: {str(e)}",
                context={"walkthrough_id": walkthrough_id}
            )
            return None
    
    @staticmethod
    async def update_walkthrough_status(walkthrough_id: str, status: str, context: Optional[Dict] = None, error: Optional[str] = None) -> bool:
        """Update walkthrough status."""
        try:
            return await database_service.update_walkthrough_status(walkthrough_id, status, context, error)
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughStatusUpdateError",
                f"Failed to update walkthrough status: {str(e)}",
                context={"walkthrough_id": walkthrough_id, "status": status}
            )
            return False
    
    @staticmethod
    async def process_walkthrough_video(walkthrough_id: str) -> Dict[str, Any]:
        """Process walkthrough video (basic processing)."""
        try:
            # Update status to processing
            await database_service.update_walkthrough_status(walkthrough_id, "processing")
            
            # TODO: Implement actual video processing logic
            # This would include your existing video processing code
            
            # Update status to completed
            await database_service.update_walkthrough_status(walkthrough_id, "completed")
            
            return {"status": "success", "message": "Walkthrough processed successfully"}
            
        except Exception as e:
            # Log error and update status
            await database_service.log_processing_error(
                "WalkthroughProcessingError",
                f"Failed to process walkthrough: {str(e)}",
                context={"walkthrough_id": walkthrough_id}
            )
            await database_service.update_walkthrough_status(walkthrough_id, "failed", error=str(e))
            return {"status": "error", "message": str(e)}
    
    @staticmethod
    async def process_walkthrough_video_comprehensive(walkthrough_id: str) -> Dict[str, Any]:
        """Process walkthrough video with comprehensive analysis."""
        try:
            # Update status to processing
            await database_service.update_walkthrough_status(walkthrough_id, "processing")
            
            # TODO: Implement comprehensive video processing logic
            # This would include:
            # - Video frame extraction and UI detection
            # - DOM data processing and interaction extraction
            # - Timeline synchronization
            # - AI-powered element extraction and flow analysis
            
            # Update status to completed
            await database_service.update_walkthrough_status(walkthrough_id, "completed")
            
            return {"status": "success", "message": "Comprehensive walkthrough processing completed"}
            
        except Exception as e:
            # Log error and update status
            await database_service.log_processing_error(
                "WalkthroughComprehensiveProcessingError",
                f"Failed to process walkthrough comprehensively: {str(e)}",
                context={"walkthrough_id": walkthrough_id}
            )
            await database_service.update_walkthrough_status(walkthrough_id, "failed", error=str(e))
            return {"status": "error", "message": str(e)}
    
    @staticmethod
    async def get_pending_walkthroughs() -> list:
        """Get all pending walkthroughs."""
        try:
            from .postgres.postgres_session import get_postgres_session
            async with get_postgres_session() as session:
                repo = WalkthroughRepository(session)
                walkthroughs = await repo.get_pending_walkthroughs()
                return [w.to_dict() for w in walkthroughs]
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughQueryError",
                f"Failed to get pending walkthroughs: {str(e)}"
            )
            return []
    
    
    @staticmethod
    async def get_walkthroughs_for_organization(
        client_key: str, 
        limit: int = 50, 
        offset: int = 0
    ) -> Dict[str, Any]:
        """Get walkthroughs for an organization."""
        try:
            async with get_postgres_session() as session:
                org_repo = OrganizationRepository(session)
                walkthrough_repo = WalkthroughRepository(session)
                
                # Find organization by client_key (legacy_firestore_id)
                organization = await org_repo.get_by_id(client_key)
                if not organization:
                    organization = await org_repo.get_by_legacy_firestore_id(client_key)
                    if not organization:
                        raise ValueError(f"Organization not found for clientKey: {client_key}")
                
                # Get walkthroughs for the organization
                walkthroughs = await walkthrough_repo.get_by_organization_id(
                    str(organization.id), limit=limit, offset=offset
                )
                
                # Convert to response format
                walkthrough_list = []
                for walkthrough in walkthroughs:
                    walkthrough_dict = walkthrough.to_dict()
                    # Map fields for frontend compatibility
                    walkthrough_data = {
                        "id": walkthrough_dict.get("id"),
                        "legacy_firestore_id": walkthrough_dict.get("legacy_firestore_id", ""),
                        "organization_id": walkthrough_dict.get("organization_id"),
                        "user_id": walkthrough_dict.get("created_by_user_id", ""),
                        "title": walkthrough_dict.get("title"),
                        "description": walkthrough_dict.get("description"),
                        "video_url": walkthrough_dict.get("video_url"),
                        "video_storage_path": walkthrough_dict.get("video_storage_path"),
                        "file_name": walkthrough_dict.get("file_name"),
                        "thumbnail_url": walkthrough_dict.get("thumbnail_url"),
                        "status": walkthrough_dict.get("status"),
                        "context": walkthrough_dict.get("context"),
                        "created_at": walkthrough_dict.get("created_at"),
                        "updated_at": walkthrough_dict.get("updated_at")
                    }
                    walkthrough_list.append(walkthrough_data)
                
                return {
                    "walkthroughs": walkthrough_list,
                    "total": len(walkthrough_list)
                }
                
        except ValueError:
            raise
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughListError",
                f"Failed to get walkthroughs for organization: {str(e)}",
                context={"client_key": client_key}
            )
            raise Exception(f"Failed to fetch walkthroughs: {str(e)}")
    
    @staticmethod
    async def create_walkthrough(
        client_key: str,
        user_id: Optional[str] ,
        title: str,
        description: Optional[str],
        video_url: str,
        video_storage_path: str,
        file_name: str
    ) -> Dict[str, Any]:
        """Create a new walkthrough."""
        try:
            async with get_postgres_session() as session:
                org_repo = OrganizationRepository(session)
                walkthrough_repo = WalkthroughRepository(session)
                
                # Find organization by client_key (legacy_firestore_id)
                organization = await org_repo.get_by_id(client_key)
                if not organization:
                    organization = await org_repo.get_by_legacy_firestore_id(client_key)
                if not organization:
                    raise ValueError(f"Organization not found for clientKey: {client_key}")
                
                userID = organization.created_by_user_id
                if user_id is not None:
                    userID = uuid.UUID(user_id)
                
                # Create walkthrough data
                walkthrough_data = {
                    "legacy_firestore_id": str(uuid.uuid4()),  # Generate legacy ID for compatibility
                    "organization_id": organization.id,
                    "created_by_user_id": userID,
                    "title": title,
                    "description": description,
                    "video_url": video_url,
                    "video_storage_path": video_storage_path,
                    "file_name": file_name,
                    "status": "uploading"
                }
                
                # Create walkthrough
                walkthrough = await walkthrough_repo.create_walkthrough(walkthrough_data)
                
                return {
                    "id": walkthrough.legacy_firestore_id,
                    "message": "Walkthrough created successfully"
                }
                
        except ValueError:
            raise
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughCreationError",
                f"Failed to create walkthrough: {str(e)}",
                context={"client_key": client_key, "title": title}
            )
            raise Exception(f"Failed to create walkthrough: {str(e)}")
    
    @staticmethod
    async def update_walkthrough(
        walkthrough_id: str,
        update_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Update a walkthrough."""
        try:
            async with get_postgres_session() as session:
                walkthrough_repo = WalkthroughRepository(session)
                
                # Update walkthrough by legacy firestore ID
                walkthrough = await walkthrough_repo.update_by_legacy_firestore_id(
                    walkthrough_id, update_data
                )
                
                if not walkthrough:
                    return None
                
                # Convert to response format
                walkthrough_dict = walkthrough.to_dict()
                return {
                    "id": walkthrough_dict.get("legacy_firestore_id", walkthrough_dict.get("id")),
                    "organization_id": walkthrough_dict.get("organization_id"),
                    "user_id": walkthrough_dict.get("created_by_user_id", ""),
                    "title": walkthrough_dict.get("title"),
                    "description": walkthrough_dict.get("description"),
                    "video_url": walkthrough_dict.get("video_url"),
                    "video_storage_path": walkthrough_dict.get("video_storage_path"),
                    "file_name": walkthrough_dict.get("file_name"),
                    "thumbnail_url": walkthrough_dict.get("thumbnail_url"),
                    "status": walkthrough_dict.get("status"),
                    "context": walkthrough_dict.get("context"),
                    "created_at": walkthrough_dict.get("created_at"),
                    "updated_at": walkthrough_dict.get("updated_at")
                }
                
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughUpdateError",
                f"Failed to update walkthrough: {str(e)}",
                context={"walkthrough_id": walkthrough_id, "update_data": update_data}
            )
            raise Exception(f"Failed to update walkthrough: {str(e)}")
    
    @staticmethod
    async def delete_walkthrough(walkthrough_id: str) -> None:
        """Delete a walkthrough."""
        try:
            async with get_postgres_session() as session:
                walkthrough_repo = WalkthroughRepository(session)
                
                # Delete walkthrough by legacy firestore ID
                success = await walkthrough_repo.delete_by_id(walkthrough_id)
                if (not success):
                    success = await walkthrough_repo.delete_by_legacy_firestore_id(walkthrough_id)
                
                if (not success):
                    raise ValueError(f"Walkthrough not found for ID: {walkthrough_id}")
                
        except ValueError:
            raise
        except Exception as e:
            await database_service.log_processing_error(
                "WalkthroughDeleteError",
                f"Failed to delete walkthrough: {str(e)}",
                context={"walkthrough_id": walkthrough_id}
            )
            raise Exception(f"Failed to delete walkthrough: {str(e)}")

# Global instance
walkthrough_service = WalkthroughService() 