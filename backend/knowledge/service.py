"""
Knowledge Asset Service.

Handles processing of org-level knowledge assets (PDFs, markdown/text files,
videos, URLs).
Reuses existing extractors from the onboarding module.
Unlike the interviewer flow, files persist in storage after processing.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from onboarding.services.url_extractor import UrlContentExtractor
from onboarding.services.pdf_extractor import PdfContentExtractor
from onboarding.services.text_extractor import TextContentExtractor
from onboarding.services.video_processor import OnboardingVideoProcessor
from storage.service import StorageService

logger = logging.getLogger(__name__)


class KnowledgeAssetService:
    """Service for managing org-level knowledge assets."""

    def __init__(
        self,
        db_session: AsyncSession,
        storage: Optional[StorageService] = None,
    ):
        self.db_session = db_session
        self.repository = KnowledgeAssetRepository(db_session)
        self._storage = storage

    @property
    def storage(self) -> StorageService:
        if self._storage is None:
            self._storage = StorageService()
        return self._storage

    async def create_asset_record(
        self,
        organization_id: UUID,
        user_id: UUID,
        storage_path: str,
        filename: str,
        file_type: str,
        title: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
    ):
        """
        Create a knowledge asset DB record with 'processing' status.

        Does NOT perform any extraction — the caller is responsible for
        triggering processing (either via Step Functions or inline).
        """
        asset = await self.repository.create_asset(
            organization_id=organization_id,
            created_by_user_id=user_id,
            asset_type=file_type,
            title=title or filename,
            filename=filename,
            storage_path=storage_path,
            file_size_bytes=file_size_bytes,
        )
        await self.repository.update_asset(asset.id, processing_status='processing')
        await self.db_session.commit()
        asset = await self.repository.get_by_id(asset.id)
        return asset

    async def process_asset_by_id(self, asset_id: UUID):
        """
        Load an asset by ID and run extraction inline.

        This is the fallback path when Step Functions is disabled.
        """
        asset = await self.repository.get_by_id(asset_id)
        if not asset:
            raise ValueError(f"Asset {asset_id} not found")

        try:
            file_type = asset.asset_type
            if file_type == 'pdf':
                result = await self._process_pdf(
                    asset.storage_path or '', asset.filename or 'document.pdf'
                )
            elif file_type in {'markdown', 'text'}:
                result = await self._process_text_file(
                    asset.storage_path or '',
                    asset.filename or 'document.txt',
                    file_type,
                )
            elif file_type == 'video':
                result = await self._process_video(
                    asset.storage_path or '', asset.filename or 'video'
                )
            else:
                raise ValueError(f"Unsupported file type: {file_type}")

            extracted_content = result.get("extracted_content", {})
            facets = result.get("facets", {})
            summary = self._derive_summary(extracted_content, file_type)

            await self.repository.update_asset(
                asset.id,
                processing_status='completed',
                extracted_content=extracted_content,
                facets=facets,
                summary=summary,
                processed_at=datetime.now(timezone.utc),
            )
            await self.db_session.commit()

        except Exception as e:
            logger.error(f"Failed to process asset {asset_id}: {e}")
            await self.db_session.rollback()
            await self.repository.update_asset(
                asset.id,
                processing_status='failed',
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def upload_and_process_file(
        self,
        organization_id: UUID,
        user_id: UUID,
        storage_path: str,
        filename: str,
        file_type: str,
        title: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
    ):
        """
        Create an asset record and process a file-based asset.

        Unlike the interviewer flow, the file is NOT deleted after processing —
        it persists in storage for the org.
        """
        asset = await self.repository.create_asset(
            organization_id=organization_id,
            created_by_user_id=user_id,
            asset_type=file_type,
            title=title or filename,
            filename=filename,
            storage_path=storage_path,
            file_size_bytes=file_size_bytes,
        )
        await self.db_session.commit()

        try:
            await self.repository.update_asset(asset.id, processing_status='processing')
            await self.db_session.commit()

            if file_type == 'pdf':
                result = await self._process_pdf(storage_path, filename)
            elif file_type in {'markdown', 'text'}:
                result = await self._process_text_file(storage_path, filename, file_type)
            elif file_type == 'video':
                result = await self._process_video(storage_path, filename)
            else:
                raise ValueError(f"Unsupported file type: {file_type}")

            extracted_content = result.get("extracted_content", {})
            facets = result.get("facets", {})
            summary = self._derive_summary(extracted_content, file_type)

            await self.repository.update_asset(
                asset.id,
                processing_status='completed',
                extracted_content=extracted_content,
                facets=facets,
                summary=summary,
                processed_at=datetime.now(timezone.utc),
            )
            await self.db_session.commit()

            asset = await self.repository.get_by_id(asset.id)
            return asset

        except Exception as e:
            logger.error(f"Failed to process file asset {asset.id}: {e}")
            await self.db_session.rollback()
            await self.repository.update_asset(
                asset.id,
                processing_status='failed',
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def add_url_asset(
        self,
        organization_id: UUID,
        user_id: UUID,
        url: str,
        title: Optional[str] = None,
    ):
        """Create a URL asset and extract its content."""
        asset = await self.repository.create_asset(
            organization_id=organization_id,
            created_by_user_id=user_id,
            asset_type='url',
            title=title or url,
            url=url,
            url_type='landing_page',
        )
        await self.db_session.commit()

        try:
            await self.repository.update_asset(asset.id, processing_status='processing')
            await self.db_session.commit()

            extractor = UrlContentExtractor()
            result = await extractor.extract_url_content(url)

            extracted_content = result.get("extracted_content", {})
            facets = result.get("facets", {})
            summary = self._derive_summary(extracted_content, 'url')

            await self.repository.update_asset(
                asset.id,
                processing_status='completed',
                extracted_content=extracted_content,
                facets=facets,
                summary=summary,
                processed_at=datetime.now(timezone.utc),
            )
            await self.db_session.commit()

            asset = await self.repository.get_by_id(asset.id)
            return asset

        except Exception as e:
            logger.error(f"Failed to process URL asset {asset.id}: {e}")
            await self.db_session.rollback()
            await self.repository.update_asset(
                asset.id,
                processing_status='failed',
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def add_documentation_url_asset(
        self,
        organization_id: UUID,
        user_id: UUID,
        url: str,
        title: Optional[str] = None,
        documentation_source_id: Optional[UUID] = None,
    ):
        """Create a knowledge asset record for a documentation URL.

        The actual crawling is handled by the router's background task.
        This just creates the display record so the UI can show progress.
        """
        asset = await self.repository.create_asset(
            organization_id=organization_id,
            created_by_user_id=user_id,
            documentation_source_id=documentation_source_id,
            asset_type='url',
            title=title or url,
            url=url,
            url_type='documentation',
        )
        # Set to processing immediately (create_asset hardcodes 'pending')
        await self.repository.update_asset(asset.id, processing_status='processing')
        await self.db_session.commit()
        asset = await self.repository.get_by_id(asset.id)
        return asset

    async def refresh_url_asset(self, asset_id: UUID):
        """Re-process a URL asset by re-extracting its content."""
        asset = await self.repository.get_by_id(asset_id)
        if not asset:
            raise ValueError("Asset not found")
        if asset.asset_type != 'url':
            raise ValueError("Only URL assets can be refreshed")
        if not asset.url:
            raise ValueError("Asset has no URL")

        try:
            await self.repository.update_asset(asset.id, processing_status='processing')
            await self.db_session.commit()

            extractor = UrlContentExtractor()
            result = await extractor.extract_url_content(asset.url)

            extracted_content = result.get("extracted_content", {})
            facets = result.get("facets", {})
            summary = self._derive_summary(extracted_content, 'url')

            await self.repository.update_asset(
                asset.id,
                processing_status='completed',
                extracted_content=extracted_content,
                facets=facets,
                summary=summary,
                processed_at=datetime.now(timezone.utc),
            )
            await self.db_session.commit()

            return await self.repository.get_by_id(asset.id)

        except Exception as e:
            logger.error(f"Failed to refresh URL asset {asset.id}: {e}")
            await self.db_session.rollback()
            await self.repository.update_asset(
                asset.id,
                processing_status='failed',
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def refresh_asset(self, asset_id: UUID):
        """Re-process an asset from its persisted source."""
        asset = await self.repository.get_by_id(asset_id)
        if not asset:
            raise ValueError("Asset not found")

        if asset.asset_type == "url":
            return await self.refresh_url_asset(asset_id)

        if asset.asset_type not in {"pdf", "markdown", "text", "video"}:
            raise ValueError(f"Unsupported asset type for refresh: {asset.asset_type}")
        if not asset.storage_path:
            raise ValueError("File asset has no storage path")

        try:
            await self.repository.update_asset(asset.id, processing_status="processing")
            await self.db_session.commit()

            if asset.asset_type == "pdf":
                result = await self._process_pdf(asset.storage_path, asset.filename or asset.title or "document.pdf")
            elif asset.asset_type in {"markdown", "text"}:
                result = await self._process_text_file(
                    asset.storage_path,
                    asset.filename or asset.title or "document.txt",
                    asset.asset_type,
                )
            elif asset.asset_type == "video":
                result = await self._process_video(asset.storage_path, asset.filename or asset.title or "video")
            else:
                raise ValueError(f"Unsupported asset type for refresh: {asset.asset_type}")

            extracted_content = result.get("extracted_content", {})
            facets = result.get("facets", {})
            summary = self._derive_summary(extracted_content, asset.asset_type)

            await self.repository.update_asset(
                asset.id,
                processing_status="completed",
                extracted_content=extracted_content,
                facets=facets,
                summary=summary,
                processed_at=datetime.now(timezone.utc),
                processing_error=None,
            )
            await self.db_session.commit()

            return await self.repository.get_by_id(asset.id)
        except Exception as e:
            logger.error(f"Failed to refresh asset {asset.id}: {e}")
            await self.db_session.rollback()
            await self.repository.update_asset(
                asset.id,
                processing_status="failed",
                processing_error=str(e),
            )
            await self.db_session.commit()
            raise

    async def delete_asset(self, asset_id: UUID) -> bool:
        """Delete an asset and its storage file (if applicable)."""
        asset = await self.repository.get_by_id(asset_id)
        if not asset:
            return False

        # Delete file from storage if it's a file asset
        if asset.storage_path:
            try:
                await self.storage.delete_file(asset.storage_path)
                logger.info(f"Deleted storage file: {asset.storage_path}")
            except Exception as e:
                logger.error(f"Failed to delete storage file {asset.storage_path}: {e}")
                raise

        result = await self.repository.delete_asset(asset_id)
        await self.db_session.commit()
        return result

    async def _process_pdf(self, storage_path: str, filename: str) -> dict:
        """Download and extract content from a PDF."""
        logger.info(f"Processing PDF: {filename}")

        try:
            file_info = await asyncio.to_thread(self.storage.get_file_info, storage_path)
        except Exception:
            raise Exception(f"PDF file not found in storage: {storage_path}")

        max_pdf_bytes = 100 * 1024 * 1024
        file_size = file_info.get('size', 0)
        if file_size > max_pdf_bytes:
            raise Exception(f"PDF too large ({file_size // (1024*1024)}MB). Max is 100MB.")

        pdf_bytes = await asyncio.to_thread(self.storage.download_file, storage_path)

        extractor = PdfContentExtractor()
        return await extractor.extract_pdf_content(pdf_bytes, filename)

    async def _process_video(self, storage_path: str, filename: str) -> dict:
        """Download and extract content from a video."""
        logger.info(f"Processing video: {filename}")

        try:
            await asyncio.to_thread(self.storage.get_file_info, storage_path)
        except Exception:
            raise Exception(f"Video file not found in storage: {storage_path}")

        video_url = self.storage.get_public_url(storage_path)
        processor = OnboardingVideoProcessor()
        result = await processor.process_video(
            video_url=video_url,
            video_storage_path=storage_path,
        )

        if result.get("status") == "failed":
            raise Exception(result.get("error", "Video processing failed"))

        facets = result.get("facets", {})
        return {
            "extracted_content": {
                "filename": filename,
                "completeness_score": result.get("completeness_score", 0),
                "source_type": "video",
                "document_type": facets.pop("document_type", "demo_video"),
                "summary": facets.pop("summary", "") or (result.get("raw_analysis") or "")[:3000],
            },
            "facets": facets,
        }

    async def _process_text_file(self, storage_path: str, filename: str, file_type: str) -> dict:
        """Download and extract content from a markdown or plain-text file."""
        logger.info(f"Processing {file_type} file: {filename}")

        try:
            await asyncio.to_thread(self.storage.get_file_info, storage_path)
        except Exception:
            raise Exception(f"{file_type.title()} file not found in storage: {storage_path}")

        file_bytes = await asyncio.to_thread(self.storage.download_file, storage_path)

        extractor = TextContentExtractor()
        return await extractor.extract_text_content(file_bytes, filename, source_type=file_type)

    def _derive_summary(self, extracted_content: dict, asset_type: str) -> Optional[str]:
        """Extract a human-readable summary from processed content."""
        if not extracted_content:
            return None

        # Try direct summary field
        summary = extracted_content.get("summary")
        if summary:
            return summary[:2000]

        # For URLs, try title + description
        if asset_type == 'url':
            title = extracted_content.get("title", "")
            desc = extracted_content.get("description", "")
            if title or desc:
                parts = [p for p in [title, desc] if p]
                return ". ".join(parts)[:2000]

        if asset_type in {'markdown', 'text'}:
            text = extracted_content.get("text", "")
            if text:
                return text[:2000]

        return None
