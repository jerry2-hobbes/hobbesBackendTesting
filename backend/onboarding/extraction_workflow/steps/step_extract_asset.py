"""
Step: extract_asset

Runs inside the Map state — one invocation per file/URL.
Downloads, extracts content, and returns structured facets.

Input step_data keys (from Map item):
    - item_type: "video" | "pdf" | "url" | "markdown" | "text"
    - storage_path: for video/pdf
    - url: for url type
    - filename: for video/pdf
    - label: human-readable source label
    - index: position in the original list

Output:
    - extracted_content: dict of extracted content
    - facets: structured facets dict
    - asset_info: metadata about the processed asset
"""

import logging
import os
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from onboarding.extraction_workflow.base import ExtractionStepResult

logger = logging.getLogger(__name__)

# Maximum video file size: 500 MB
MAX_VIDEO_BYTES = 500 * 1024 * 1024


async def execute(
    *,
    session: AsyncSession,
    organization_id: str,
    interviewer_id: Optional[str],
    user_id: Optional[str],
    step_data: dict[str, Any],
) -> ExtractionStepResult:
    """Extract content and facets from a single asset."""
    item_type = step_data.get("item_type", "unknown")
    label = step_data.get("label", "unknown")

    logger.info("Extracting asset: type=%s label=%s", item_type, label)

    try:
        if item_type == "url":
            result = await _extract_url(step_data.get("url", ""))
        elif item_type == "pdf":
            result = await _extract_pdf(
                step_data.get("storage_path", ""),
                step_data.get("filename", "file.pdf"),
            )
        elif item_type == "video":
            result = await _extract_video(
                step_data.get("storage_path", ""),
                step_data.get("filename", "video.mp4"),
            )
        elif item_type in ("markdown", "text"):
            result = await _extract_text(
                step_data.get("storage_path", ""),
                step_data.get("filename", "file.txt"),
                source_type=item_type,
            )
        else:
            return ExtractionStepResult(
                status="failed",
                interviewer_id=interviewer_id,
                error=f"Unknown item_type: {item_type}",
                asset_info=step_data,
            )

        return ExtractionStepResult(
            status="continue",
            interviewer_id=interviewer_id,
            extracted_content=result.get("extracted_content", {}),
            facets=result.get("facets", {}),
            asset_info={
                "item_type": item_type,
                "label": label,
                "index": step_data.get("index", 0),
                "filename": step_data.get("filename"),
                "storage_path": step_data.get("storage_path"),
                "url": step_data.get("url"),
                "asset_id": step_data.get("asset_id"),
            },
        )

    except Exception as e:
        logger.error("Failed to extract asset %s: %s", label, e, exc_info=True)
        return ExtractionStepResult(
            status="failed",
            interviewer_id=interviewer_id,
            error=str(e),
            extracted_content={},
            facets={},
            asset_info=step_data,
        )


async def _extract_url(url: str) -> dict[str, Any]:
    """Extract content and facets from a URL."""
    from onboarding.services.url_extractor import UrlContentExtractor

    extractor = UrlContentExtractor()
    result = await extractor.extract_url_content(url)
    return {
        "extracted_content": result.get("extracted_content", {}),
        "facets": result.get("facets", {}),
    }


async def _extract_pdf(storage_path: str, filename: str) -> dict[str, Any]:
    """Extract content and facets from a PDF file."""
    from onboarding.services.pdf_extractor import PdfContentExtractor
    from storage.service import StorageService

    storage = StorageService()

    # Verify file exists
    try:
        storage.get_file_info(storage_path)
    except Exception:
        raise Exception(
            f"PDF file not found in storage: {storage_path}. "
            "The upload may have failed or timed out."
        )

    pdf_bytes = storage.download_file(storage_path)

    max_pdf_bytes = 100 * 1024 * 1024  # 100 MB
    if len(pdf_bytes) > max_pdf_bytes:
        raise Exception(
            f"PDF file too large ({len(pdf_bytes) // (1024 * 1024)}MB). "
            f"Maximum size is {max_pdf_bytes // (1024 * 1024)}MB."
        )

    extractor = PdfContentExtractor()
    result = await extractor.extract_pdf_content(pdf_bytes, filename)
    return {
        "extracted_content": result.get("extracted_content", {}),
        "facets": result.get("facets", {}),
    }


async def _extract_text(storage_path: str, filename: str, source_type: str = "text") -> dict[str, Any]:
    """Extract content and facets from a markdown or text file."""
    from onboarding.services.text_extractor import TextContentExtractor
    from storage.service import StorageService

    storage = StorageService()

    try:
        storage.get_file_info(storage_path)
    except Exception:
        raise Exception(
            f"Text file not found in storage: {storage_path}. "
            "The upload may have failed or timed out."
        )

    file_bytes = storage.download_file(storage_path)

    extractor = TextContentExtractor()
    result = await extractor.extract_text_content(file_bytes, filename, source_type)
    return {
        "extracted_content": result.get("extracted_content", {}),
        "facets": result.get("facets", {}),
    }


async def _extract_video(storage_path: str, filename: str) -> dict[str, Any]:
    """Extract content and facets from a video file using Gemini.

    Rate-limit retries are handled inside OnboardingVideoProcessor
    (_analyze_video_with_gemini has its own exponential backoff), so
    this function calls process_video once and surfaces whatever it
    returns.
    """
    from storage.service import StorageService
    from onboarding.services.video_processor import OnboardingVideoProcessor

    storage = StorageService()

    # Verify file exists
    try:
        storage.get_file_info(storage_path)
    except Exception:
        raise Exception(
            f"Video file not found in storage: {storage_path}. "
            "The upload may have failed or timed out."
        )

    video_url = storage.get_public_url(storage_path)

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
