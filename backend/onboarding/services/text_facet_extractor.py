"""
Shared text facet extraction utilities.

This module centralizes Gemini-based business facet extraction for any source
that provides plain text input, such as crawled pages and uploaded text files.
"""

import json
import logging
import os
from typing import Any, Dict

logger = logging.getLogger(__name__)

_MAX_TEXT_CHARS = 15000
_MODEL_NAME = "gemini-3.1-pro-preview"


async def extract_business_facets_from_text(
    text: str,
    title: str,
    *,
    source_label: str = "document",
    summary_label: str = "document",
) -> Dict[str, Any]:
    """Extract structured business facets from plain text using Gemini."""
    if not text:
        return {}

    try:
        import google.genai as genai

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return {}

        client = genai.Client(api_key=api_key)
        truncated_text = text[:_MAX_TEXT_CHARS] if len(text) > _MAX_TEXT_CHARS else text

        prompt = f"""
Extract business information from this {source_label} and return as JSON:

Title: {title}

Content:
---
{truncated_text}
---

Return a JSON object with:
{{
    "document_type": "pitch_deck|product_spec|case_study|faq|competitor_analysis|sales_collateral|support_docs|other",
    "summary": "A 3-5 sentence summary of what this {summary_label} covers, its key points, and its purpose",
    "product": {{"name": "...", "description": "...", "category": "...", "primary_function": "..."}},
    "value_propositions": [{{"statement": "...", "benefit": "..."}}],
    "features": [{{"name": "...", "description": "..."}}],
    "use_cases": [{{"scenario": "...", "solution": "..."}}],
    "target_audience": {{"primary_personas": [...], "industries": [...], "pain_points": [...]}},
    "messaging": {{"tone": "...", "key_phrases": [...], "positioning": "..."}},
    "pricing": {{"model": "...", "tiers_mentioned": [...], "pricing_info": "..."}},
    "objections": [{{"objection": "...", "response": "..."}}],
    "integrations": [...],
    "calls_to_action": [...]
}}

Only include information actually present in the content.
Return ONLY valid JSON, no markdown.
"""

        response = client.models.generate_content(
            model=_MODEL_NAME,
            contents=prompt,
        )

        json_text = response.text.strip()
        if json_text.startswith("```json"):
            json_text = json_text[7:]
        if json_text.startswith("```"):
            json_text = json_text[3:]
        if json_text.endswith("```"):
            json_text = json_text[:-3]

        return json.loads(json_text.strip())

    except Exception as e:
        logger.error(f"Failed to extract facets from text: {e}")
        return {}
