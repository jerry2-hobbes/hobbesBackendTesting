"""
PDF Content Extractor Service.

Extracts business facets from PDF files by uploading to Gemini Files API
(which natively supports PDF) and running the same facet extraction prompt
used for URL content.
"""

import json
import logging
import os
import tempfile
import asyncio
from typing import Dict, Any, Optional

import google.genai as genai

logger = logging.getLogger(__name__)


class PdfContentExtractor:
    """Extracts content and business facets from PDF files using Gemini."""

    def __init__(self):
        self.api_key = os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables")
        self.client = genai.Client(api_key=self.api_key)

    async def extract_pdf_content(
        self,
        pdf_bytes: bytes,
        filename: str
    ) -> Dict[str, Any]:
        """
        Extract content and business facets from a PDF file.

        Args:
            pdf_bytes: Raw PDF file bytes
            filename: Original filename for logging

        Returns:
            {"extracted_content": {...}, "facets": {...}}
        """
        temp_path = None
        uploaded_file = None

        try:
            logger.info(f"Processing PDF: {filename} ({len(pdf_bytes)} bytes)")

            # Write to temp file
            with tempfile.NamedTemporaryFile(
                delete=False, suffix='.pdf'
            ) as temp_file:
                temp_file.write(pdf_bytes)
                temp_path = temp_file.name

            # Upload to Gemini Files API
            uploaded_file = self.client.files.upload(file=temp_path)
            logger.info(f"Uploaded PDF to Gemini: {uploaded_file.name}")

            # Wait for file to become active
            max_wait = 120  # 2 minutes for PDFs
            waited = 0
            while waited < max_wait:
                file_info = self.client.files.get(name=uploaded_file.name)
                if file_info.state == "ACTIVE":
                    break
                elif file_info.state == "FAILED":
                    raise Exception("Gemini file processing failed")
                await asyncio.sleep(5)
                waited += 5

            if waited >= max_wait:
                raise Exception("PDF file did not become active within timeout")

            # Extract business facets
            facets = await self._extract_facets(uploaded_file)

            # Build extracted content summary
            extracted_content = {
                "filename": filename,
                "file_size_bytes": len(pdf_bytes),
                "source_type": "pdf",
                "document_type": facets.pop("document_type", "other"),
                "summary": facets.pop("summary", ""),
            }

            logger.info(
                f"PDF processing complete for {filename}: "
                f"{len(facets.get('features', []))} features extracted"
            )

            return {
                "extracted_content": extracted_content,
                "facets": facets
            }

        except Exception as e:
            logger.error(f"Failed to process PDF {filename}: {e}", exc_info=True)
            raise

        finally:
            # Cleanup temp file
            if temp_path and os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except Exception as e:
                    logger.warning(f"Failed to cleanup temp PDF: {e}")

            # Delete from Gemini
            if uploaded_file:
                try:
                    self.client.files.delete(name=uploaded_file.name)
                except Exception as e:
                    logger.warning(f"Failed to delete Gemini file: {e}")

    async def _extract_facets(self, uploaded_file) -> Dict[str, Any]:
        """Extract business facets from the uploaded PDF via Gemini."""
        prompt = """
Extract business information from this PDF document and return as JSON.
This may be a pitch deck, sales deck, product overview, or other business document.

Return a JSON object with:
{
    "document_type": "pitch_deck|product_spec|case_study|faq|competitor_analysis|sales_collateral|support_docs|other",
    "summary": "A 3-5 sentence summary of what this document covers, its key points, and its purpose",
    "product": {"name": "...", "description": "...", "category": "...", "primary_function": "..."},
    "value_propositions": [{"statement": "...", "benefit": "...", "evidence": "..."}],
    "features": [{"name": "...", "description": "...", "use_case": "..."}],
    "use_cases": [{"scenario": "...", "solution": "...", "persona": "..."}],
    "target_audience": {"primary_personas": [...], "company_size": "...", "industries": [...], "pain_points": [...]},
    "messaging": {"tone": "...", "key_phrases": [...], "positioning": "...", "differentiators": [...]},
    "pricing": {"model": "...", "tiers_mentioned": [...], "pricing_info": "..."},
    "objections": [{"objection": "...", "response": "..."}],
    "integrations": [...],
    "calls_to_action": [...]
}

Only include information actually present in the document.
Return ONLY valid JSON, no markdown.
"""

        response = self.client.models.generate_content(
            model="gemini-3.1-pro-preview",
            contents=[uploaded_file, prompt]
        )

        json_text = response.text.strip()
        if json_text.startswith("```json"):
            json_text = json_text[7:]
        if json_text.startswith("```"):
            json_text = json_text[3:]
        if json_text.endswith("```"):
            json_text = json_text[:-3]

        return json.loads(json_text.strip())
