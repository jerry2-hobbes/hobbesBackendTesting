"""
Presentation Processing Service.

Handles the complete workflow for uploading and processing PowerPoint presentations:
1. Accept PPTX file upload
2. Convert PPTX to PDF
3. Extract each slide as PNG image
4. Upload slide images to Supabase Storage
5. Analyze each slide with Gemini Vision
6. Return structured deck and slide data
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Optional

from fastapi import UploadFile, HTTPException
from google.genai import types
import google.genai as genai
from pdf2image import convert_from_path, pdfinfo_from_path
from PIL import Image
from pptx import Presentation

from voice_pipeline.core.models import PresentationDeck, PresentationSlide
from storage.service import StorageService
from services.langfuse_service import trace_generation

logger = logging.getLogger(__name__)


class PresentationService:
    """Service for processing and analyzing presentation decks."""

    def __init__(self, storage_service: StorageService, gemini_api_key: str):
        """
        Initialize the presentation service.

        Args:
            storage_service: Supabase storage service instance
            gemini_api_key: Google Gemini API key for slide analysis
        """
        self.storage = storage_service
        self.gemini_api_key = gemini_api_key
        self.gemini_client = genai.Client(api_key=gemini_api_key)

    async def process_presentation(
        self,
        file: UploadFile,
        organization_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        storage_path_override: Optional[str] = None,
        deck_id_override: Optional[uuid.UUID] = None,
    ) -> tuple[PresentationDeck, list[PresentationSlide]]:
        """
        Process a PowerPoint or PDF presentation: convert, extract, analyze.

        Args:
            file: Uploaded PPTX or PDF file
            organization_id: Organization uploading the presentation
            title: Optional presentation title (auto-detected if not provided)
            description: Optional presentation description

        Returns:
            Tuple of (PresentationDeck, list[PresentationSlide])

        Raises:
            HTTPException: If processing fails
        """
        logger.info(
            "[PRESENTATION] Starting processing for org=%s, filename=%s",
            organization_id,
            file.filename
        )

        # Determine file type
        is_pdf = file.filename.lower().endswith('.pdf')
        is_pptx = file.filename.lower().endswith('.pptx')

        if not is_pdf and not is_pptx:
            raise HTTPException(
                status_code=400,
                detail="Only .pptx and .pdf files are supported"
            )

        # Create temp directory for processing
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            try:
                # Step 1: Save uploaded file
                original_path = temp_path / file.filename
                contents = await file.read()
                original_path.write_bytes(contents)

                logger.info("[PRESENTATION] Saved file to %s", original_path)

                # Step 2: Extract title if not provided (PPTX only)
                if not title:
                    if is_pptx:
                        title = await self._extract_presentation_title(original_path)
                    else:
                        # Use filename without extension for PDFs
                        title = original_path.stem

                # Step 3: Get PDF path (convert if PPTX, use directly if PDF)
                if is_pptx:
                    pdf_path = await self._convert_pptx_to_pdf(original_path, temp_path)
                    logger.info("[PRESENTATION] Converted to PDF: %s", pdf_path)
                else:
                    pdf_path = original_path
                    logger.info("[PRESENTATION] Using PDF directly: %s", pdf_path)

                # Step 4: Extract slide count from PDF
                total_slides = await self._get_pdf_page_count(pdf_path)

                logger.info("[PRESENTATION] Total slides: %d", total_slides)

                # Step 5: Upload original file to Supabase (using already-read contents)
                if storage_path_override:
                    storage_path = storage_path_override
                else:
                    storage_path = await self._upload_file_contents(
                        contents,
                        file.filename,
                        organization_id,
                        is_pdf=is_pdf
                    )

                logger.info("[PRESENTATION] Uploaded file to storage: %s", storage_path)

                # Step 6: Create deck object
                deck = PresentationDeck(
                    deck_id=deck_id_override or uuid.uuid4(),
                    organization_id=organization_id,
                    filename=file.filename,
                    title=title,
                    description=description,
                    total_slides=total_slides,
                    storage_path=storage_path,
                )

                # Step 7: Convert PDF to images and process each slide
                slides = await self._process_slides(
                    pdf_path=pdf_path,
                    deck_id=deck.deck_id,
                    organization_id=organization_id,
                    total_slides=total_slides
                )

                logger.info(
                    "[PRESENTATION] ✓ Successfully processed %d slides",
                    len(slides)
                )

                return deck, slides

            except Exception as e:
                logger.error(
                    "[PRESENTATION] ✗ Failed to process presentation: %s",
                    str(e),
                    exc_info=True
                )
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to process presentation: {str(e)}"
                )

    async def _extract_presentation_title(self, pptx_path: Path) -> str:
        """Extract title from first slide or use filename."""
        try:
            prs = await asyncio.to_thread(Presentation, str(pptx_path))

            # Try to get title from first slide
            if prs.slides and len(prs.slides) > 0:
                first_slide = prs.slides[0]

                # Check for title shape
                if hasattr(first_slide, 'shapes'):
                    for shape in first_slide.shapes:
                        if hasattr(shape, 'has_text_frame') and shape.has_text_frame:
                            if shape.text.strip():
                                return shape.text.strip()

            # Fallback to filename without extension
            return pptx_path.stem

        except Exception as e:
            logger.warning(
                "[PRESENTATION] Could not extract title: %s, using filename",
                str(e)
            )
            return pptx_path.stem

    async def _get_slide_count(self, pptx_path: Path) -> int:
        """Get number of slides in presentation."""
        try:
            prs = await asyncio.to_thread(Presentation, str(pptx_path))
            return len(prs.slides)
        except Exception as e:
            logger.error("[PRESENTATION] Could not count slides: %s", str(e))
            raise

    async def _get_pdf_page_count(self, pdf_path: Path) -> int:
        """Get number of pages in a PDF file."""
        try:
            info = await asyncio.to_thread(pdfinfo_from_path, str(pdf_path))
            page_count = info.get('Pages', 0)

            if page_count == 0:
                raise ValueError("PDF appears to have 0 pages")

            return page_count

        except Exception as e:
            logger.error("[PRESENTATION] Could not count PDF pages: %s", str(e))
            raise HTTPException(
                status_code=500,
                detail=f"Failed to read PDF page count: {str(e)}"
            )

    async def _convert_pptx_to_pdf(self, pptx_path: Path, output_dir: Path) -> Path:
        """
        Convert PPTX to PDF using LibreOffice CLI.

        Falls back to python-pptx if LibreOffice is not available.
        """
        pdf_path = output_dir / f"{pptx_path.stem}.pdf"

        # Try LibreOffice first (more reliable)
        try:
            result = await asyncio.to_thread(
                subprocess.run,
                [
                    "libreoffice",
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(output_dir),
                    str(pptx_path)
                ],
                capture_output=True,
                text=True,
                timeout=60
            )

            if result.returncode == 0 and pdf_path.exists():
                logger.info("[PRESENTATION] Converted with LibreOffice")
                return pdf_path

            logger.warning(
                "[PRESENTATION] LibreOffice conversion failed: %s",
                result.stderr
            )

        except (subprocess.TimeoutExpired, FileNotFoundError) as e:
            logger.warning(
                "[PRESENTATION] LibreOffice not available: %s",
                str(e)
            )

        # Fallback: python-pptx export (limited support)
        try:
            # Note: python-pptx doesn't have built-in PDF export
            # This would require additional libraries like reportlab
            # For now, raise an error if LibreOffice is not available
            raise HTTPException(
                status_code=500,
                detail="LibreOffice is required for PPTX to PDF conversion. "
                       "Please install LibreOffice on the server."
            )

        except Exception as e:
            logger.error("[PRESENTATION] PDF conversion failed: %s", str(e))
            raise

    async def _upload_file_contents(
        self,
        file_contents: bytes,
        filename: str,
        organization_id: str,
        is_pdf: bool = False
    ) -> str:
        """Upload original PPTX or PDF file to Supabase Storage from bytes."""
        # Generate storage path
        timestamp = int(os.times().system)
        storage_path = f"presentations/{organization_id}/{timestamp}_{filename}"

        # Determine content type
        content_type = (
            "application/pdf" if is_pdf
            else "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        )

        # Upload to Supabase
        result = self.storage.supabase.storage.from_(
            self.storage.bucket_name
        ).upload(
            path=storage_path,
            file=file_contents,
            file_options={
                "content-type": content_type,
                "cache-control": "3600",
                "upsert": "true"
            }
        )

        if hasattr(result, 'error') and result.error:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to upload presentation: {result.error}"
            )

        return storage_path

    async def _process_slides(
        self,
        pdf_path: Path,
        deck_id: uuid.UUID,
        organization_id: str,
        total_slides: int
    ) -> list[PresentationSlide]:
        """
        Convert PDF pages to images and analyze each slide.

        Args:
            pdf_path: Path to PDF file
            deck_id: Parent deck UUID
            organization_id: Organization ID
            total_slides: Total number of slides

        Returns:
            List of analyzed PresentationSlide objects
        """
        slides = []

        # Convert PDF to images (one per page)
        logger.info("[PRESENTATION] Converting PDF to images...")

        try:
            images = await asyncio.to_thread(
                convert_from_path,
                str(pdf_path),
                dpi=150,  # Good balance of quality and size
                fmt='png'
            )
        except Exception as e:
            logger.error("[PRESENTATION] PDF to image conversion failed: %s", str(e))
            raise HTTPException(
                status_code=500,
                detail=f"Failed to convert PDF to images: {str(e)}. "
                       "Ensure poppler-utils is installed."
            )

        logger.info("[PRESENTATION] Converted %d pages to images", len(images))

        # Process each slide
        for idx, image in enumerate(images, start=1):
            logger.info("[PRESENTATION] Processing slide %d/%d", idx, total_slides)

            try:
                # Upload slide image to Supabase
                image_url = await self._upload_slide_image(
                    image=image,
                    organization_id=organization_id,
                    deck_id=deck_id,
                    slide_number=idx
                )

                # Analyze slide with Gemini Vision
                analysis = await self._analyze_slide_with_gemini(image, idx)

                # Create slide object
                slide = PresentationSlide(
                    slide_id=uuid.uuid4(),
                    deck_id=deck_id,
                    slide_number=idx,
                    image_url=image_url,
                    title=analysis.get("title", f"Slide {idx}"),
                    content_summary=analysis.get("content_summary", ""),
                    key_points=analysis.get("key_points", []),
                    visual_description=analysis.get("visual_description", ""),
                    topics=analysis.get("topics", []),
                    use_case=analysis.get("use_case", "")
                )

                slides.append(slide)

                logger.info(
                    "[PRESENTATION] ✓ Slide %d: %s",
                    idx,
                    slide.title
                )

            except Exception as e:
                logger.error(
                    "[PRESENTATION] Failed to process slide %d: %s",
                    idx,
                    str(e),
                    exc_info=True
                )
                # Continue processing other slides
                continue

        return slides

    async def _upload_slide_image(
        self,
        image: Image.Image,
        organization_id: str,
        deck_id: uuid.UUID,
        slide_number: int
    ) -> str:
        """Upload slide image to Supabase Storage and return public URL."""
        # Save image to temp file
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as temp_file:
            await asyncio.to_thread(image.save, temp_file.name, 'PNG', optimize=True)
            temp_file_path = temp_file.name

        try:
            # Read image bytes
            def read_file(path):
                with open(path, 'rb') as f:
                    return f.read()

            image_bytes = await asyncio.to_thread(read_file, temp_file_path)

            # Generate storage path
            storage_path = f"presentation_slides/{organization_id}/{deck_id}/slide_{slide_number}.png"

            # Upload to Supabase
            result = self.storage.supabase.storage.from_(
                self.storage.bucket_name
            ).upload(
                path=storage_path,
                file=image_bytes,
                file_options={
                    "content-type": "image/png",
                    "cache-control": "3600",
                    "upsert": "true"
                }
            )

            if hasattr(result, 'error') and result.error:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to upload slide image: {result.error}"
                )

            # Get public URL
            public_url = self.storage.supabase.storage.from_(
                self.storage.bucket_name
            ).get_public_url(storage_path)

            return public_url

        finally:
            # Clean up temp file
            if os.path.exists(temp_file_path):
                os.unlink(temp_file_path)

    async def _analyze_slide_with_gemini(
        self,
        image: Image.Image,
        slide_number: int
    ) -> dict:
        """
        Analyze slide image with Gemini Vision to extract structured information.

        Returns:
            Dictionary with: title, content_summary, key_points, visual_description, topics, use_case
        """
        # Save image to temp file for Gemini
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as temp_file:
            await asyncio.to_thread(image.save, temp_file.name, 'PNG')
            temp_file_path = temp_file.name

        uploaded_file = None
        try:
            # Upload image to Gemini
            uploaded_file = await asyncio.to_thread(
                self.gemini_client.files.upload,
                file=temp_file_path,
            )

            # Comprehensive analysis prompt
            prompt = """
Analyze this presentation slide in detail and extract the following information as JSON:

{
  "title": "Main heading or title of the slide (string)",
  "content_summary": "Comprehensive 2-3 sentence summary of all content on this slide (string)",
  "key_points": ["List", "of", "main", "bullet", "points", "or", "takeaways"],
  "visual_description": "Description of charts, diagrams, images, or visual elements (string)",
  "topics": ["List", "of", "main", "topics", "or", "keywords"],
  "use_case": "When should an agent show this slide? (e.g., 'pricing questions', 'technical architecture', 'feature overview') (string)"
}

Be thorough and extract ALL text and information visible on the slide.
Focus on making the use_case field actionable for an AI sales agent.

Return ONLY valid JSON, no markdown or code blocks.
"""

            # Call Gemini Vision
            response = await asyncio.to_thread(
                self.gemini_client.models.generate_content,
                model="gemini-3.1-pro-preview",
                contents=[uploaded_file, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json"
                ),
            )

            # Parse JSON response
            import json
            response_text = response.text.strip()

            # Remove markdown code blocks if present
            if response_text.startswith("```json"):
                response_text = response_text[7:]
            if response_text.startswith("```"):
                response_text = response_text[3:]
            if response_text.endswith("```"):
                response_text = response_text[:-3]

            analysis = json.loads(response_text.strip())

            # Extract token usage from Gemini response
            usage = None
            if hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage = {
                    "input_tokens": (
                        getattr(response.usage_metadata, 'prompt_token_count', None)
                        or getattr(response.usage_metadata, 'input_token_count', None)
                    ),
                    "output_tokens": (
                        getattr(response.usage_metadata, 'candidates_token_count', None)
                        or getattr(response.usage_metadata, 'output_token_count', None)
                    ),
                    "total_tokens": getattr(response.usage_metadata, 'total_token_count', None),
                }

            # Trace to Langfuse
            trace_generation(
                name="presentation-slide-analysis",
                model="gemini-3.1-pro-preview",
                input={"slide_number": slide_number},
                output={
                    "title": analysis.get("title"),
                    "num_key_points": len(analysis.get("key_points", [])),
                    "num_topics": len(analysis.get("topics", [])),
                },
                usage=usage,
                metadata={"slide_number": slide_number},
            )

            logger.info(
                "[PRESENTATION] Gemini analysis for slide %d: %s",
                slide_number,
                analysis.get("title", "Untitled")
            )

            return analysis

        except Exception as e:
            logger.error(
                "[PRESENTATION] Gemini analysis failed for slide %d: %s",
                slide_number,
                str(e),
                exc_info=True
            )
            trace_generation(
                name="presentation-slide-analysis",
                model="gemini-3.1-pro-preview",
                input={"slide_number": slide_number},
                output={"error": str(e)},
                level="ERROR",
            )

            # Return minimal data on failure
            return {
                "title": f"Slide {slide_number}",
                "content_summary": "Analysis unavailable",
                "key_points": [],
                "visual_description": "Could not analyze visual elements",
                "topics": [],
                "use_case": "General information"
            }

        finally:
            # Clean up temp file
            if os.path.exists(temp_file_path):
                os.unlink(temp_file_path)

            # Delete uploaded file from Gemini
            if uploaded_file is not None:
                try:
                    await asyncio.to_thread(
                        self.gemini_client.files.delete,
                        name=uploaded_file.name
                    )
                except Exception:
                    pass
