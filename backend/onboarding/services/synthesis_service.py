"""
Asset Synthesis Service.

Takes individually extracted content from multiple documents and produces
a unified, deduplicated, conflict-resolved company profile using a reasoning
model (Claude with extended thinking).

This runs once per interviewer creation — not per message — so we invest
in the highest-quality model for the deepest cross-document reasoning.
"""

import json
import logging
import os
from typing import Dict, Any

from anthropic import AsyncAnthropic
from .interview_planner_service import INTERVIEW_TOPICS

logger = logging.getLogger(__name__)

SYNTHESIS_MODEL = os.getenv("SYNTHESIS_MODEL", "claude-opus-4-6")


class AssetSynthesisService:
    """Synthesizes extracted content from multiple assets into a unified company profile."""

    def __init__(self):
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY not found in environment variables")
        self.client = AsyncAnthropic(api_key=api_key)

    async def synthesize(
        self,
        extracted_content: Dict[str, Any],
        facets: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Reason across all extracted assets to build a unified company profile.

        Args:
            extracted_content: Dict of asset_key -> extracted content (with document_type, summary)
            facets: Merged facets from all assets (may contain duplicates/conflicts)

        Returns:
            Synthesized company profile as a structured dict
        """
        # Build the document inventory for the prompt
        doc_inventory = self._build_document_inventory(extracted_content)

        if not doc_inventory:
            logger.warning("No documents to synthesize — returning empty synthesis")
            return {}

        synthesis_prompt = self._build_synthesis_prompt(doc_inventory, facets)

        logger.info(
            f"Running cross-document synthesis with {SYNTHESIS_MODEL} "
            f"across {len(doc_inventory)} documents"
        )

        try:
            response = await self.client.messages.create(
                model=SYNTHESIS_MODEL,
                max_tokens=16000,
                thinking=self._build_thinking_config(),
                messages=[{"role": "user", "content": synthesis_prompt}],
            )

            # Extract the text content (skip thinking blocks)
            result_text = ""
            for block in response.content:
                if block.type == "text":
                    result_text = block.text
                    break

            if not result_text:
                logger.error("Synthesis returned no text content")
                return {}

            # Parse JSON from response
            synthesis = self._parse_json_response(result_text)

            if synthesis:
                logger.info(
                    f"Synthesis complete: "
                    f"{len(synthesis.get('product_understanding', {}).get('core_features', []))} features, "
                    f"{len(synthesis.get('confidence_assessment', {}).get('conflicts', []))} conflicts, "
                    f"{len(synthesis.get('confidence_assessment', {}).get('unknown', []))} unknowns"
                )
            else:
                logger.error("Failed to parse synthesis JSON")

            return synthesis or {}

        except Exception as e:
            logger.error(f"Synthesis failed: {e}", exc_info=True)
            return {}

    def _build_thinking_config(self) -> Dict[str, Any]:
        """
        Build the Anthropic thinking config for the configured synthesis model.

        Claude Opus 4.6 uses adaptive thinking and rejects manual budget fields.
        Older models still use explicit thinking budgets.
        """
        model_name = SYNTHESIS_MODEL.lower()

        if "opus-4-6" in model_name:
            return {
                "type": "adaptive",
            }

        return {
            "type": "enabled",
            "budget_tokens": 10000,
        }

    def _build_document_inventory(
        self,
        extracted_content: Dict[str, Any],
    ) -> list[Dict[str, str]]:
        """Build a list of documents with their type, key, and summary."""
        docs = []
        for key, content in sorted(extracted_content.items()):
            if key.endswith("_error") or not isinstance(content, dict):
                continue

            doc_type = content.get("document_type", "other")
            summary = content.get("summary", "")
            if not summary:
                summary = content.get("text", "")[:500]
            if not summary:
                continue

            # Build a human-readable label
            if key == "website":
                label = f"Website ({content.get('url', '')})"
            elif key == "knowledge_base":
                label = f"Knowledge Base ({content.get('url', '')})"
            elif content.get("filename"):
                label = f"{content.get('source_type', 'file').title()}: {content['filename']}"
            else:
                label = key

            docs.append({
                "key": key,
                "label": label,
                "document_type": doc_type,
                "summary": summary[:2000],
            })

        return docs

    def _build_synthesis_prompt(
        self,
        doc_inventory: list[Dict[str, str]],
        facets: Dict[str, Any],
    ) -> str:
        """Build the synthesis prompt."""
        # Format document inventory
        docs_section = ""
        for i, doc in enumerate(doc_inventory, 1):
            docs_section += (
                f"\n{i}. [{doc['document_type']}] {doc['label']}\n"
                f"   Summary: {doc['summary']}\n"
            )

        # Format facets (trim to avoid token overflow)
        facets_json = json.dumps(facets, indent=2, default=str)
        if len(facets_json) > 30000:
            facets_json = facets_json[:30000] + "\n... (truncated)"
        allowed_topics = ", ".join(
            f"{topic['id']} ({topic['name']})"
            for topic in INTERVIEW_TOPICS
            if topic.get("id") and topic.get("name")
        )

        return f"""You have been given extracted content from multiple documents about a company's product.

Your goal: build the knowledge foundation for an AI agent that will present and demo
this product as their best sales rep would. The agent needs to position the product
compellingly, navigate prospect questions confidently, handle objections naturally,
and know when to highlight what.

Reason across ALL documents to build this understanding. Think like a top sales rep
studying these materials before their first day — what do you need to internalize
to represent this product authentically?

DOCUMENTS PROVIDED:
{docs_section}

EXTRACTED FACETS (may contain duplicates and conflicts):
{facets_json}

Produce a unified company profile as JSON:
{{
  "company_profile": {{
    "name": "...",
    "one_liner": "What they do in one sentence",
    "detailed_description": "2-3 paragraph description synthesized across all sources",
    "category": "...",
    "primary_function": "..."
  }},
  "positioning": {{
    "market_position": "How they position themselves",
    "target_segments": ["..."],
    "key_differentiators": ["..."],
    "competitive_landscape": "What we can infer about their competitive position"
  }},
  "product_understanding": {{
    "core_features": [{{"name": "...", "description": "...", "confidence": "high|medium|low", "sources": ["..."]}}],
    "use_cases": [{{"scenario": "...", "persona": "...", "solution": "...", "confidence": "high|medium|low", "sources": ["..."]}}],
    "integrations": ["..."],
    "technical_details": "..."
  }},
  "customer_context": {{
    "primary_personas": [{{"title": "...", "pain_points": ["..."], "goals": ["..."]}}],
    "company_size": "...",
    "industries": ["..."],
    "buying_process": "What we can infer"
  }},
  "sales_context": {{
    "value_propositions": [{{"statement": "...", "evidence": "...", "confidence": "high|medium|low", "sources": ["..."]}}],
    "objection_responses": [{{"objection": "...", "response": "...", "confidence": "high|medium|low", "sources": ["..."]}}],
    "pricing": {{"model": "...", "details": "...", "confidence": "high|medium|low"}},
    "calls_to_action": ["..."]
  }},
  "messaging": {{
    "tone": "...",
    "key_phrases": ["..."],
    "positioning_statement": "...",
    "social_proof": ["..."]
  }},
  "demo_strategy": {{
    "ideal_narrative_arc": "How a great demo of this product should flow",
    "wow_moments": ["Key moments/features that make prospects lean in"],
    "common_prospect_questions": ["Questions prospects are likely to ask"],
    "key_proof_points": ["Evidence, stats, or stories that build credibility"],
    "what_to_emphasize": "What their best rep would highlight first",
    "what_to_avoid": "Topics or framings that would weaken the pitch"
  }},
  "confidence_assessment": {{
    "well_understood": [{{"topic_id": "one of: {allowed_topics}", "area": "Area where we have strong, consistent info across sources"}}],
    "partially_understood": [{{"topic_id": "one of: {allowed_topics}", "area": "Area with some info but gaps or conflicts"}}],
    "unknown": [{{"topic_id": "one of: {allowed_topics}", "question": "Specific unresolved question the interview should ask"}}],
    "conflicts": [{{"topic_id": "one of: {allowed_topics}", "topic": "...", "source_a": "...", "source_b": "...", "question_to_ask": "..."}}]
  }},
  "source_map": {{
    "document_types": {{"asset_key": "pitch_deck|product_spec|..."}},
    "authority_ranking": "Which documents are most authoritative for which topics"
  }}
}}

IMPORTANT:
- Always attach the most appropriate `topic_id` from this list when populating confidence_assessment items: {allowed_topics}
- When sources conflict, DO NOT guess which is correct. Flag the conflict clearly with
  what each source says. These will become interview questions for the team to answer.
- Deduplicate: if the same feature appears in 3 documents, consolidate into one entry
  with all sources cited.
- Identify what's MISSING — what would you still need to know to fully understand this business?
- Be specific and detailed, not generic. Use actual names, numbers, and specifics from the documents.

Return ONLY valid JSON, no markdown code blocks."""

    def _parse_json_response(self, text: str) -> Dict[str, Any] | None:
        """Parse JSON from the model response, handling markdown fences."""
        text = text.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]

        try:
            return json.loads(text.strip())
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse synthesis JSON: {e}")
            # Try to find JSON object in the text
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start:end])
                except json.JSONDecodeError:
                    pass
            return None
