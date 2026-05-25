"""
URL Content Extractor Service.

Extracts and processes content from URLs using Exa API,
with fallback to direct HTTP extraction.
Extracted from AssetProcessingService for reuse in the simplified interviewer flow.
"""

import logging
import os
from typing import Dict, Any

from exa_py import Exa
from .text_facet_extractor import extract_business_facets_from_text

logger = logging.getLogger(__name__)


class UrlContentExtractor:
    """Extracts content and business facets from URLs."""

    def __init__(self):
        exa_api_key = os.getenv("EXA_API_KEY")
        self.exa = Exa(api_key=exa_api_key) if exa_api_key else None

    async def extract_url_content(self, url: str) -> Dict[str, Any]:
        """
        Extract content from a URL and derive business facets.

        Args:
            url: The URL to process

        Returns:
            {"extracted_content": {...}, "facets": {...}}
        """
        logger.info(f"Extracting content from URL: {url}")

        if not self.exa:
            logger.warning("Exa not available, using fallback extraction")
            return await self._extract_fallback(url)

        try:
            result = self.exa.get_contents(
                urls=[url],
                text=True,
                summary=True,
                livecrawl="preferred",
                livecrawl_timeout=15000
            )

            if not result.results:
                raise Exception("No content returned from Exa")

            content_result = result.results[0]

            facets = await self._extract_facets_from_text(
                getattr(content_result, "text", ""),
                getattr(content_result, "title", "")
            )

            extracted_content = {
                "url": url,
                "title": getattr(content_result, "title", ""),
                "text": getattr(content_result, "text", ""),
                "source_type": "url",
                "document_type": facets.pop("document_type", "other"),
                "summary": facets.pop("summary", "") or getattr(content_result, "summary", ""),
            }

            return {
                "extracted_content": extracted_content,
                "facets": facets
            }

        except Exception as e:
            logger.error(f"Exa extraction failed for {url}: {e}")
            return await self._extract_fallback(url)

    async def _extract_fallback(self, url: str) -> Dict[str, Any]:
        """Fallback URL processing when Exa is not available."""
        import httpx

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, timeout=30.0, follow_redirects=False)
                response.raise_for_status()
                text = response.text

            from html.parser import HTMLParser

            class TextExtractor(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.text_parts = []
                    self.in_script = False
                    self.in_style = False

                def handle_starttag(self, tag, attrs):
                    if tag in ('script', 'style'):
                        self.in_script = tag == 'script'
                        self.in_style = tag == 'style'

                def handle_endtag(self, tag):
                    if tag in ('script', 'style'):
                        self.in_script = False
                        self.in_style = False

                def handle_data(self, data):
                    if not self.in_script and not self.in_style:
                        self.text_parts.append(data.strip())

            extractor = TextExtractor()
            extractor.feed(text)
            plain_text = " ".join(filter(None, extractor.text_parts))

            facets = await self._extract_facets_from_text(plain_text, "")

            extracted_content = {
                "url": url,
                "text": plain_text[:10000],
                "title": "",
                "source_type": "url",
                "document_type": facets.pop("document_type", "other"),
                "summary": facets.pop("summary", ""),
            }

            return {
                "extracted_content": extracted_content,
                "facets": facets
            }

        except Exception as e:
            logger.error(f"Fallback URL extraction failed for {url}: {e}")
            return {
                "extracted_content": {"url": url, "error": str(e)},
                "facets": {}
            }

    async def _extract_facets_from_text(
        self,
        text: str,
        title: str
    ) -> Dict[str, Any]:
        """Extract business facets from text content using Gemini."""
        return await extract_business_facets_from_text(
            text,
            title,
            source_label="web content",
            summary_label="page",
        )
