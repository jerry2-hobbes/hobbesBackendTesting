"""
Text Content Extractor Service.

Extracts business facets from plain-text and markdown files by decoding the
uploaded file contents and running the shared text-to-facets helper.
"""

from typing import Any, Dict

from .text_facet_extractor import extract_business_facets_from_text


class TextContentExtractor:
    """Extracts content and business facets from markdown and text files."""

    async def extract_text_content(
        self,
        file_bytes: bytes,
        filename: str,
        source_type: str,
    ) -> Dict[str, Any]:
        """Decode a text file and extract business facets from its content."""
        text = self._decode_text(file_bytes)
        normalized_text = self._normalize_text(text)

        facets = await self._extract_facets_from_text(normalized_text, filename)
        extracted_content = {
            "filename": filename,
            "file_size_bytes": len(file_bytes),
            "source_type": source_type,
            "text": normalized_text[:20000],
            "document_type": facets.pop("document_type", "other"),
            "summary": facets.pop("summary", ""),
        }

        return {
            "extracted_content": extracted_content,
            "facets": facets,
        }

    @staticmethod
    def _decode_text(file_bytes: bytes) -> str:
        """Decode text using a few common encodings before failing."""
        for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
            try:
                return file_bytes.decode(encoding)
            except UnicodeDecodeError:
                continue

        raise ValueError("Unable to decode text file. Please upload a UTF-8 or plain text document.")

    @staticmethod
    def _normalize_text(text: str) -> str:
        """Normalize line endings and trim excessive whitespace."""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        return normalized

    async def _extract_facets_from_text(
        self,
        text: str,
        title: str,
    ) -> Dict[str, Any]:
        """Extract business facets from text content using Gemini."""
        return await extract_business_facets_from_text(
            text,
            title,
            source_label="document",
            summary_label="document",
        )
