"""
Exa API Integration for User Enrichment

Simple service that enriches user profiles with professional data from Exa.
"""

import logging
import os
from typing import Dict, Optional
from exa_py import Exa

logger = logging.getLogger(__name__)


class ExaEnrichmentService:
    """Service for enriching user data using Exa API."""

    def __init__(self):
        self.api_key = os.getenv("EXA_API_KEY")
        if not self.api_key:
            logger.warning("EXA_API_KEY not found in environment variables")
        else:
            self.exa = Exa(api_key=self.api_key)

    async def enrich_user(
        self,
        email: Optional[str] = None,
        full_name: Optional[str] = None,
        location: Optional[str] = None
    ) -> Dict[str, Optional[str]]:
        """
        Enrich user data using Exa API.

        Args:
            email: User's email address
            full_name: User's full name
            location: User's location (city, country, etc.)

        Returns:
            Dict containing:
            - company: Company name
            - company_description: Brief description of the company
            - role: Job title/role
            - education: Educational background
        """
        if not self.api_key:
            logger.warning("Exa API key not configured, skipping enrichment")
            return self._empty_result()

        if not email and not full_name:
            logger.warning("No email or name provided for enrichment")
            return self._empty_result()

        try:
            # Build query
            query = f"""find people matching the following:
name: {full_name or 'N/A'}
email: {email or 'N/A'}
location: {location or 'N/A'}

return structured output:
{{
Company: text,
Company_Description: short text,
role: text,
education: text,
}}
"""

            logger.info(f"[Exa Enrichment] Searching for: {full_name} ({email})")

            # Call Exa with structured schema
            result = self.exa.search_and_contents(
                query,
                type="auto",
                summary={
                    "schema": {
                        "description": "Schema describing company and role information",
                        "type": "object",
                        "properties": {
                            "company": {
                                "description": "Name of the company"
                            },
                            "company_description": {
                                "description": "Brief description of the company"
                            },
                            "role": {
                                "description": "Job role or position title"
                            },
                            "education": {
                                "description": "Educational background or requirements"
                            }
                        },
                        "required": ["company", "company_description", "role", "education"],
                        "additional_properties": False
                    }
                }
            )

            if not result.results:
                logger.info("[Exa Enrichment] No results found")
                return self._empty_result()

            # Get summary from first result
            first_result = result.results[0]

            # The summary is returned as a string containing JSON, parse it
            summary = first_result.summary if hasattr(first_result, 'summary') else None

            if not summary:
                logger.warning("No summary in result")
                return self._empty_result()

            # If summary is a string, try to parse it as JSON
            if isinstance(summary, str):
                import json
                try:
                    summary = json.loads(summary)
                except Exception:
                    logger.warning(f"Could not parse summary as JSON: {summary}")
                    return self._empty_result()

            enriched_data = {
                "company": summary.get("company") if isinstance(summary, dict) else None,
                "company_description": summary.get("company_description") if isinstance(summary, dict) else None,
                "role": summary.get("role") if isinstance(summary, dict) else None,
                "education": summary.get("education") if isinstance(summary, dict) else None,
            }

            logger.info(f"[Exa Enrichment] Extracted: {enriched_data}")
            return enriched_data

        except Exception as e:
            logger.error(f"[Exa Enrichment] Error: {e}", exc_info=True)
            return self._empty_result()

    def _empty_result(self) -> Dict[str, Optional[str]]:
        """Return empty enrichment result."""
        return {
            "company": None,
            "company_description": None,
            "role": None,
            "education": None,
        }


# Singleton instance
exa_enrichment_service = ExaEnrichmentService()
