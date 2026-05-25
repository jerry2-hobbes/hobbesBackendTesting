"""
Interviewer Context Service for Video Segmentation.

Builds product/business context from the organization's primary interviewer
training data to guide Gemini during video segmentation and metadata generation.

The interviewer is the org's canonical training workspace — it accumulates
knowledge from websites, documents, videos, and interview sessions over time.
By injecting this context into segmentation prompts, Gemini can produce
segment labels, descriptions, and boundaries that align with the org's
actual product terminology, features, and sales messaging.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.onboarding_repository import OnboardingRepository

logger = logging.getLogger(__name__)

# Hard cap on the context string to avoid blowing up prompt token budgets.
_MAX_CONTEXT_CHARS = 6000


async def fetch_interviewer_context(
    session: AsyncSession,
    organization_id: UUID,
) -> Optional[Dict[str, Any]]:
    """
    Load the primary interviewer's training data for an organization.

    Returns a dict with the raw interviewer fields useful for segmentation,
    or ``None`` if the org has no primary interviewer or it has not finished
    processing.
    """
    repo = OnboardingRepository(session)
    interviewer = await repo.get_primary_interviewer_by_organization(organization_id)

    if not interviewer:
        logger.debug(
            "[INTERVIEWER_CTX] No primary interviewer found for org %s",
            organization_id,
        )
        return None

    if interviewer.processing_status not in ("completed", "processing"):
        logger.debug(
            "[INTERVIEWER_CTX] Interviewer %s not ready (status=%s)",
            interviewer.id,
            interviewer.processing_status,
        )
        return None

    return {
        "interviewer_id": str(interviewer.id),
        "name": interviewer.name,
        "facets": interviewer.facets or {},
        "synthesis": interviewer.synthesis or {},
        "video_overview": interviewer.video_overview or {},
        "knowledge_profile": (
            interviewer.knowledge_profile.knowledge_profile
            if interviewer.knowledge_profile
            else {}
        ),
    }


def build_segmentation_context(
    interviewer_data: Dict[str, Any],
) -> str:
    """
    Distill interviewer training data into a concise prompt section that
    guides Gemini's segmentation and labeling decisions.

    The returned string is designed to be prepended to the ``custom_instructions``
    parameter of ``GeminiSegmentSuggestionService.suggest_segments``.
    """
    sections: List[str] = []

    # --- Product identity ---------------------------------------------------
    facets = interviewer_data.get("facets") or {}
    product_info = facets.get("product") or {}
    product_name = product_info.get("name") or product_info.get("product_name", "")
    product_desc = product_info.get("description") or product_info.get("tagline", "")

    if product_name or product_desc:
        parts = []
        if product_name:
            parts.append(f"Product: {product_name}")
        if product_desc:
            parts.append(f"Description: {product_desc}")
        sections.append("\n".join(parts))

    # --- Features & capabilities -------------------------------------------
    features = facets.get("features") or []
    if isinstance(features, list) and features:
        feature_names = []
        for feature in features[:15]:
            if isinstance(feature, dict):
                name = feature.get("name") or feature.get("title", "")
                if name:
                    feature_names.append(name)
            elif isinstance(feature, str):
                feature_names.append(feature)
        if feature_names:
            sections.append("Key features: " + ", ".join(feature_names))

    # --- Value propositions ------------------------------------------------
    value_props = facets.get("value_propositions") or []
    if isinstance(value_props, list) and value_props:
        prop_texts = []
        for prop in value_props[:8]:
            if isinstance(prop, dict):
                text = prop.get("text") or prop.get("description", "")
                if text:
                    prop_texts.append(text)
            elif isinstance(prop, str):
                prop_texts.append(prop)
        if prop_texts:
            sections.append("Value propositions:\n- " + "\n- ".join(prop_texts))

    # --- Use cases ---------------------------------------------------------
    use_cases = facets.get("use_cases") or []
    if isinstance(use_cases, list) and use_cases:
        case_texts = []
        for case in use_cases[:8]:
            if isinstance(case, dict):
                text = case.get("title") or case.get("description", "")
                if text:
                    case_texts.append(text)
            elif isinstance(case, str):
                case_texts.append(case)
        if case_texts:
            sections.append("Use cases:\n- " + "\n- ".join(case_texts))

    # --- Synthesis summary -------------------------------------------------
    synthesis = interviewer_data.get("synthesis") or {}
    synthesis_summary = synthesis.get("summary") or synthesis.get("overview", "")
    if synthesis_summary and isinstance(synthesis_summary, str):
        sections.append(f"Business summary: {synthesis_summary[:800]}")

    # --- Knowledge profile topics ------------------------------------------
    knowledge_profile = interviewer_data.get("knowledge_profile") or {}
    if isinstance(knowledge_profile, dict):
        topic_summaries = []
        for topic_id, topic_data in knowledge_profile.items():
            if isinstance(topic_data, dict):
                summary = topic_data.get("summary", "")
                if summary:
                    topic_summaries.append(f"- {topic_id}: {summary[:200]}")
        if topic_summaries:
            sections.append(
                "Training knowledge areas:\n" + "\n".join(topic_summaries[:10])
            )

    # --- Video overview (if available) -------------------------------------
    video_overview = interviewer_data.get("video_overview") or {}
    if isinstance(video_overview, dict):
        overview_text = video_overview.get("overview", "")
        if overview_text and isinstance(overview_text, str):
            sections.append(f"Existing video overview: {overview_text[:400]}")

    if not sections:
        return ""

    context = (
        "## PRODUCT & BUSINESS CONTEXT (from organization training data)\n\n"
        "Use the following context to produce segment labels, descriptions, and "
        "topic tags that match the organization's actual product terminology, "
        "feature names, and sales messaging. Prefer the terminology below over "
        "generic descriptions.\n\n"
        + "\n\n".join(sections)
    )

    # Truncate if too long
    if len(context) > _MAX_CONTEXT_CHARS:
        context = context[: _MAX_CONTEXT_CHARS - 3] + "..."

    return context


def build_metadata_context(
    interviewer_data: Dict[str, Any],
) -> str:
    """
    Distill interviewer training data into a concise prompt section that
    guides Gemini's metadata generation for video segments.

    Similar to ``build_segmentation_context`` but phrased for the metadata
    generation pass which focuses on labels, descriptions, tags, and ai_context.
    """
    sections: List[str] = []

    facets = interviewer_data.get("facets") or {}
    product_info = facets.get("product") or {}
    product_name = product_info.get("name") or product_info.get("product_name", "")
    product_desc = product_info.get("description") or product_info.get("tagline", "")

    if product_name or product_desc:
        parts = []
        if product_name:
            parts.append(f"Product: {product_name}")
        if product_desc:
            parts.append(f"Description: {product_desc}")
        sections.append("\n".join(parts))

    features = facets.get("features") or []
    if isinstance(features, list) and features:
        feature_names = []
        for feature in features[:15]:
            if isinstance(feature, dict):
                name = feature.get("name") or feature.get("title", "")
                if name:
                    feature_names.append(name)
            elif isinstance(feature, str):
                feature_names.append(feature)
        if feature_names:
            sections.append("Key features: " + ", ".join(feature_names))

    messaging = facets.get("messaging") or {}
    if isinstance(messaging, dict):
        tone = messaging.get("tone") or messaging.get("voice", "")
        if tone:
            sections.append(f"Brand tone/voice: {tone}")

    use_cases = facets.get("use_cases") or []
    if isinstance(use_cases, list) and use_cases:
        case_texts = []
        for case in use_cases[:8]:
            if isinstance(case, dict):
                text = case.get("title") or case.get("description", "")
                if text:
                    case_texts.append(text)
            elif isinstance(case, str):
                case_texts.append(case)
        if case_texts:
            sections.append("Use cases:\n- " + "\n- ".join(case_texts))

    synthesis = interviewer_data.get("synthesis") or {}
    synthesis_summary = synthesis.get("summary") or synthesis.get("overview", "")
    if synthesis_summary and isinstance(synthesis_summary, str):
        sections.append(f"Business summary: {synthesis_summary[:600]}")

    if not sections:
        return ""

    context = (
        "Use the organization's product terminology and feature names when generating "
        "labels, descriptions, tags, and ai_context. Prefer the specific terms below "
        "over generic descriptions.\n\n"
        + "\n\n".join(sections)
    )

    if len(context) > _MAX_CONTEXT_CHARS:
        context = context[: _MAX_CONTEXT_CHARS - 3] + "..."

    return context


def merge_instructions(
    interviewer_context: str,
    user_instructions: Optional[str],
) -> Optional[str]:
    """
    Combine interviewer-derived context with optional user-provided instructions.

    Returns ``None`` when both inputs are empty.
    """
    parts = []
    if interviewer_context:
        parts.append(interviewer_context)
    if user_instructions and user_instructions.strip():
        parts.append(user_instructions.strip())

    return "\n\n".join(parts) if parts else None
