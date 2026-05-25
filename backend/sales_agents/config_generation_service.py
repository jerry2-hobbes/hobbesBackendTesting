"""
Service for generating SalesAgent configurations using Gemini 3 Pro with search grounding.

This service handles the complete workflow:
1. Gather presentation context from database
2. Call Gemini 3 Pro with search grounding for company research
3. Parse and validate the generated configuration
4. Apply the configuration to the SalesAgent
"""

import os
import asyncio
import logging
import json
import re
from types import SimpleNamespace
from typing import Optional, Dict, Any, List, Tuple
from urllib.parse import urlparse
from uuid import UUID
from datetime import datetime, timezone

from pydantic import BaseModel, Field, create_model
from google import genai
from google.genai.types import GenerateContentConfig, GoogleSearch, Tool
from sqlalchemy import select
from services.langfuse_service import trace_generation
from common.error_utils import describe_exception

from db.models.onboarding_interviewer import OnboardingInterviewer
from db.models.onboarding_interviewer_knowledge_profile import OnboardingInterviewerKnowledgeProfile
from db.models.onboarding_interviewer_session import OnboardingInterviewerSession
from db.models.onboarding_interviewer_entry import OnboardingInterviewerEntry
from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.presentation_repository import PresentationRepository
from db.repositories.sales_agent_repository import SalesAgentRepository
from voice_pipeline.services.sales_agent import build_prompt_block_migration_metadata
from voice_pipeline.services.sales_agent_service import (
    sync_sales_agent_prompt_snapshot,
)
from .config_generation_prompt import build_generation_prompt, format_presentation_slides

logger = logging.getLogger(__name__)


class GeneratedSalesAgentConfig(BaseModel):
    """Schema for AI-generated SalesAgent configuration using Gemini structured output."""

    agent_name: str = Field(description="Friendly AI agent name (e.g., 'Alex', 'Sophie') that fits the brand")
    contact_email: Optional[str] = Field(default=None, description="Contact email if found on website, or team@[domain].com format")
    company_prompt_body: str = Field(
        description="The full editable company coaching block. Return body content only with internal ## headings and no top-level wrapper heading."
    )
    tools_policy_prompt: str = Field(
        description="Org-specific tool preferences only. Return body content only with no top-level wrapper heading. Return an empty string when the global tools block is sufficient."
    )

    # Company-specific dynamic fields (auto-populated via web research)
    pricing_summary: Optional[str] = Field(default=None, description="Brief pricing model summary from public info (e.g., 'Starter, Growth, Enterprise tiers based on usage'). Leave null if not publicly available.")
    pricing_disclosure_status: str = Field(description="One of: 'publicly_available' (pricing on website), 'contact_sales' (requires sales inquiry), 'not_disclosed' (no pricing info found)")
    competitor_positioning: Optional[str] = Field(default=None, description="Comma-separated list of key competitor names in the same market (e.g., 'Competitor1, Competitor2, Competitor3'). Leave null if unknown.")
    icp_criteria: Optional[str] = Field(default=None, description="Ideal customer profile: target industries, company sizes, buyer personas, and use cases in 2-3 bullet points. Leave null if not determinable.")
    features: Optional[str] = Field(default=None, description="Key product features as a bullet-point list. Extract from product pages, feature comparison tables, and homepage highlights.")
    use_cases: Optional[str] = Field(default=None, description="Primary use cases and scenarios the product addresses. Include specific problems solved and who benefits.")
    partners: Optional[str] = Field(default=None, description="List of partners, sponsors, or strategic alliances (comma-separated). Search for partner pages, sponsor lists, or integration partners.")
    clients: Optional[str] = Field(default=None, description="Notable customers, clients, or case study references (comma-separated). Look for customer logos, testimonials, or case studies pages.")
    privacy_compliance: Optional[str] = Field(default=None, description="SPECIFIC certification and compliance names found on /security, /trust, /compliance pages. Examples: 'SOC 2 Type II, ISO 27001, GDPR, HIPAA, CCPA, PCI DSS, AICPA'. List the exact certifications mentioned on the website. Highlights of the privacy policy.")

    # Entry modal fields (shown on email capture screen)
    entry_modal_title: str = Field(description="Catchy title for email capture modal like 'Experience [Company Name]' or 'Discover [Product Name]' - should invite exploration")
    entry_modal_description: str = Field(description="1-2 sentence description for email capture modal explaining what the user will experience (e.g., 'See how our AI can transform your revenue engine')")
    entry_modal_button_text: str = Field(description="Call-to-action button text (e.g., 'Start Your Personalized Demo', 'Begin Your Journey', 'Explore Now')")


class SalesAgentConfigGeneratorService:
    """Service for generating SalesAgent configurations using Gemini with search grounding."""

    # Fields that map directly to SalesAgent model
    SALES_AGENT_FIELDS = [
        "agent_name",
        "contact_email",
        "company_prompt_body",
        "tools_policy_prompt",
        # Company-specific dynamic fields
        "pricing_summary",
        "pricing_disclosure_status",
        "competitor_positioning",
        "icp_criteria",
        "features",
        "use_cases",
        "partners",
        "clients",
        "privacy_compliance",
        # Entry modal fields (logo_url is user-uploaded, not generated)
        "entry_modal_title",
        "entry_modal_description",
        "entry_modal_button_text",
    ]

    TEXT_BLOCK_FIELDS = {
        "company_prompt_body",
        "tools_policy_prompt",
        "entry_modal_title",
        "entry_modal_description",
        "entry_modal_button_text",
    }
    PROMPT_REFRESH_EDITABLE_FIELDS = {
        "company_prompt_body",
        "tools_policy_prompt",
        "pricing_summary",
        "pricing_disclosure_status",
        "competitor_positioning",
        "icp_criteria",
        "features",
        "use_cases",
        "partners",
        "clients",
        "privacy_compliance",
        "contact_email",
    }
    PROMPT_SECTION_HEADER_RE = re.compile(r"^\s*##(?!#)\s+(.+?)\s*$")
    MARKDOWN_FENCE_RE = re.compile(
        r"^\s*```[a-zA-Z0-9_-]*\n(?P<body>[\s\S]*?)\n```\s*$"
    )
    MAX_INTERVIEW_TRANSCRIPT_ENTRIES = 24
    MAX_INTERVIEW_ENTRY_CHARS = 360
    MAX_INTERVIEW_SUMMARY_CHARS = 2400
    MAX_FACET_LIST_ITEMS = 8
    PROMPT_REFRESH_MODEL_NAME = "PromptRefreshPatch"

    def __init__(self):
        self.api_key = os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY environment variable is required")

        self.client = genai.Client(api_key=self.api_key)
        self.model = os.getenv("CONFIG_GENERATION_MODEL", "gemini-3.1-pro-preview")

    @classmethod
    def _truncate_text(cls, value: str, max_chars: int) -> str:
        """Trim long text values to keep generation prompts bounded."""
        text = (value or "").strip()
        if len(text) <= max_chars:
            return text
        return text[: max_chars - 3].rstrip() + "..."

    @classmethod
    def _build_relevant_facet_subset(cls, facets: Dict[str, Any]) -> Dict[str, Any]:
        """Select high-signal facet fields for prompt context."""
        if not isinstance(facets, dict):
            return {}

        def _trim_list(values: Any, key: str = "") -> Any:
            if not isinstance(values, list):
                return values
            trimmed = values[: cls.MAX_FACET_LIST_ITEMS]
            if len(values) > cls.MAX_FACET_LIST_ITEMS:
                trimmed.append({"_truncated_items": len(values) - cls.MAX_FACET_LIST_ITEMS})
            if key in {"features", "value_propositions", "use_cases", "objections"}:
                out = []
                for item in trimmed:
                    if isinstance(item, dict):
                        compact: Dict[str, Any] = {}
                        for field in (
                            "name",
                            "description",
                            "statement",
                            "benefit",
                            "scenario",
                            "solution",
                            "objection",
                            "response",
                            "source",
                        ):
                            if field in item and item[field]:
                                val = item[field]
                                if isinstance(val, str):
                                    val = cls._truncate_text(val, 220)
                                compact[field] = val
                        out.append(compact or item)
                    else:
                        out.append(item)
                return out
            return trimmed

        subset: Dict[str, Any] = {}
        for key in (
            "product",
            "target_audience",
            "messaging",
            "pricing",
            "features",
            "value_propositions",
            "use_cases",
            "objections",
            "integrations",
            "calls_to_action",
        ):
            value = facets.get(key)
            if not value:
                continue
            if isinstance(value, list):
                subset[key] = _trim_list(value, key=key)
            elif isinstance(value, dict):
                compact = {}
                for k, v in value.items():
                    if not v:
                        continue
                    if isinstance(v, str):
                        compact[k] = cls._truncate_text(v, 280)
                    elif isinstance(v, list):
                        compact[k] = _trim_list(v)
                    else:
                        compact[k] = v
                if compact:
                    subset[key] = compact
            else:
                if isinstance(value, str):
                    subset[key] = cls._truncate_text(value, 600)
                else:
                    subset[key] = value
        return subset

    async def _gather_interviewer_context(
        self,
        organization_id: UUID,
        session,
    ) -> Tuple[str, Optional[UUID], Optional[int]]:
        """
        Gather latest interviewer context for config generation.

        Auto-detects the most recent completed interviewer for the organization.

        Includes:
        - Structured facets from latest completed interviewer extraction
        - Latest interview session summary
        - Recent transcript excerpt (interviewer/user turns)
        - Product demo video overview (if available)

        Returns:
            Tuple of (context_string, interviewer_id or None)
        """
        try:
            # Find latest completed interviewer for the org
            interviewer_stmt = (
                select(OnboardingInterviewer)
                .where(
                    OnboardingInterviewer.organization_id == organization_id,
                    OnboardingInterviewer.is_active.is_(True),
                    OnboardingInterviewer.processing_status == "completed",
                )
                .order_by(OnboardingInterviewer.updated_at.desc())
                .limit(1)
            )
            interviewer = (await session.execute(interviewer_stmt)).scalar_one_or_none()
            if not interviewer:
                # Fallback: any completed interviewer (even inactive)
                fallback_interviewer_stmt = (
                    select(OnboardingInterviewer)
                    .where(
                        OnboardingInterviewer.organization_id == organization_id,
                        OnboardingInterviewer.processing_status == "completed",
                    )
                    .order_by(OnboardingInterviewer.updated_at.desc())
                    .limit(1)
                )
                interviewer = (await session.execute(fallback_interviewer_stmt)).scalar_one_or_none()
            if not interviewer:
                return "", None, None

            sections = []
            has_facets = False
            has_transcript = False
            has_summary = False
            profile_stmt = (
                select(OnboardingInterviewerKnowledgeProfile)
                .where(OnboardingInterviewerKnowledgeProfile.interviewer_id == interviewer.id)
                .limit(1)
            )
            profile = (await session.execute(profile_stmt)).scalar_one_or_none()
            canonical_profile = profile.knowledge_profile if profile else {}
            canonical_facets = (
                canonical_profile.get("resolved_facets")
                if isinstance(canonical_profile, dict)
                else None
            ) or interviewer.facets or {}

            facets = self._build_relevant_facet_subset(canonical_facets)
            if facets:
                sections.append(
                    "### Structured Facets\n"
                    + json.dumps(facets, indent=2, ensure_ascii=True)
                )
                has_facets = True

            confirmed_topics = canonical_profile.get("confirmed_topic_summaries", {}) if isinstance(canonical_profile, dict) else {}
            if isinstance(confirmed_topics, dict) and confirmed_topics:
                topic_lines = []
                for topic_id, payload in list(confirmed_topics.items())[:8]:
                    if not isinstance(payload, dict):
                        continue
                    topic_name = payload.get("topic_name") or topic_id
                    summary = self._truncate_text(
                        self._normalize_generated_text(payload.get("summary") or ""),
                        420,
                    )
                    if summary:
                        topic_lines.append(f"- {topic_name}: {summary}")
                if topic_lines:
                    sections.append(
                        "### Canonical Interview Knowledge\n"
                        + "\n".join(topic_lines)
                    )

            demo_strategy = canonical_profile.get("demo_strategy", {}) if isinstance(canonical_profile, dict) else {}
            if isinstance(demo_strategy, dict) and (
                demo_strategy.get("demo_flow_summary")
                or demo_strategy.get("product_capabilities")
                or demo_strategy.get("key_topics")
            ):
                demo_lines = []
                if demo_strategy.get("demo_flow_summary"):
                    demo_lines.append(f"- Flow: {demo_strategy['demo_flow_summary']}")
                if demo_strategy.get("product_capabilities"):
                    demo_lines.append(
                        "- Capabilities: "
                        + ", ".join(str(item) for item in demo_strategy["product_capabilities"][:8])
                    )
                if demo_strategy.get("key_topics"):
                    demo_lines.append(
                        "- Topics: "
                        + ", ".join(str(item) for item in demo_strategy["key_topics"][:8])
                    )
                sections.append("### Canonical Demo Strategy\n" + "\n".join(demo_lines))

            latest_session_stmt = (
                select(OnboardingInterviewerSession)
                .where(OnboardingInterviewerSession.interviewer_id == interviewer.id)
                .order_by(
                    OnboardingInterviewerSession.updated_at.desc(),
                    OnboardingInterviewerSession.created_at.desc(),
                )
                .limit(1)
            )
            latest_session = (await session.execute(latest_session_stmt)).scalar_one_or_none()

            if latest_session:
                entry_stmt = (
                    select(OnboardingInterviewerEntry)
                    .where(OnboardingInterviewerEntry.session_id == latest_session.id)
                    .order_by(OnboardingInterviewerEntry.sequence_number.desc())
                    .limit(self.MAX_INTERVIEW_TRANSCRIPT_ENTRIES)
                )
                latest_entries = list((await session.execute(entry_stmt)).scalars().all())
                latest_entries.reverse()

                transcript_lines = []
                for entry in latest_entries:
                    speaker_value = (entry.speaker or "").strip().lower()
                    speaker = "Interviewer" if speaker_value == "interviewer" else "User"
                    content = self._truncate_text(
                        self._normalize_generated_text(entry.content or ""),
                        self.MAX_INTERVIEW_ENTRY_CHARS,
                    )
                    if not content:
                        continue
                    topic = f" topic={entry.topic_id}" if entry.topic_id else ""
                    qtype = f" type={entry.question_type}" if entry.question_type else ""
                    transcript_lines.append(f"- {speaker}{topic}{qtype}: {content}")

                if transcript_lines:
                    sections.append(
                        "### Recent Interview Transcript Excerpt\n"
                        + "\n".join(transcript_lines)
                    )
                    has_transcript = True

            if latest_session and latest_session.summary:
                summary_text = self._truncate_text(
                    self._normalize_generated_text(latest_session.summary),
                    self.MAX_INTERVIEW_SUMMARY_CHARS,
                )
                sections.append(f"### Interview Summary\n{summary_text}")
                has_summary = True

            if profile and profile.confidence_by_area:
                sections.append(
                    "### Canonical Confidence By Area\n"
                    + json.dumps(profile.confidence_by_area, indent=2, ensure_ascii=True)
                )

            # Add video overview narrative if available
            if interviewer.video_overview:
                overview = interviewer.video_overview
                overview_text = overview.get("overview", "") or ""
                if overview_text:
                    sections.append(
                        "### Product Demo Video Overview\n" + overview_text
                    )

            context = "\n\n".join(sections).strip()
            if context:
                logger.info(
                    "Org %s: Loaded interviewer context (%d chars; facets=%s, transcript=%s, summary=%s)",
                    organization_id,
                    len(context),
                    has_facets,
                    has_transcript,
                    has_summary,
                )
            return context, interviewer.id, (profile.version if profile else None)
        except Exception as e:
            logger.warning("Org %s: Failed to gather interviewer context: %s", organization_id, e)
            return "", None, None

    @staticmethod
    def _normalize_generated_text(value: str) -> str:
        """Normalize whitespace in generated prompt text blocks."""
        text = (value or "").replace("\r\n", "\n")
        text = "\n".join(line.rstrip() for line in text.split("\n"))
        text = re.sub(r"(?<=\S) {2,}(?=\S)", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @classmethod
    def _strip_wrapping_markdown_fence(cls, value: str) -> str:
        """Strip one outer markdown fence wrapper if the whole field is fenced."""
        text = value or ""
        match = cls.MARKDOWN_FENCE_RE.match(text)
        if not match:
            return text
        return match.group("body")

    def _sanitize_generated_config(self, generated_config: Dict[str, Any]) -> Dict[str, Any]:
        """Apply normalization and section-boundary cleanup to generated config fields."""
        sanitized: Dict[str, Any] = {}
        for key, value in generated_config.items():
            if key in self.TEXT_BLOCK_FIELDS and isinstance(value, str):
                cleaned = self._normalize_generated_text(value)
                if key == "company_prompt_body":
                    cleaned = re.sub(
                        r"^\s*#\s+COMPANY CONTEXT AND COACHING SECTION\s*",
                        "",
                        cleaned,
                        flags=re.IGNORECASE,
                    ).strip()
                elif key == "tools_policy_prompt":
                    cleaned = re.sub(
                        r"^\s*#\s+TOOLS AND ACTION POLICY\s*",
                        "",
                        cleaned,
                        flags=re.IGNORECASE,
                    ).strip()
                sanitized[key] = cleaned
            else:
                sanitized[key] = value

        return sanitized

    async def start_generation_job(
        self,
        organization_id: UUID,
        company_website_url: str,
        presentation_deck_id: Optional[UUID] = None,
        acting_user_id: Optional[UUID] = None,
        db_session=None,
        attribute_to_gap_summary_ids: Optional[List[UUID]] = None,
    ) -> str:
        """
        Start a background config generation job.

        Args:
            organization_id: Organization UUID
            company_website_url: Primary company website URL for research
            presentation_deck_id: Optional presentation deck to include as context
            db_session: Database session
            attribute_to_gap_summary_ids: Optional list of knowledge_gap_summary
                ids to attribute the resulting prompt version to. When set, the
                background job writes the newly-created
                ``PromptVersionMetadata.id`` back to ``auto_regen_prompt_version_id``
                on those rows after a successful Langfuse sync, enabling the
                resolved-banner UI to render a prior→after prompt diff for
                training-resolved gaps. ``None`` (the default — used by the
                router-driven manual regen path) skips the writeback.

        Returns:
            Organization ID string for status polling (generation tracked on sales_agents table)
        """
        repo = SalesAgentRepository(db_session)
        agent = await repo.start_generation(
            organization_id=organization_id,
            company_website_url=company_website_url,
            created_by_user_id=acting_user_id,
        )

        # Start background task
        asyncio.create_task(self._run_generation_job(
            organization_id=organization_id,
            company_website_url=company_website_url,
            presentation_deck_id=presentation_deck_id,
            acting_user_id=acting_user_id,
            attribute_to_gap_summary_ids=(
                list(attribute_to_gap_summary_ids)
                if attribute_to_gap_summary_ids
                else None
            ),
        ))

        # Return org_id as the "job_id" for polling (since we track on the agent now)
        return str(organization_id)

    async def _run_generation_job(
        self,
        organization_id: UUID,
        company_website_url: str,
        presentation_deck_id: Optional[UUID],
        acting_user_id: Optional[UUID] = None,
        attribute_to_gap_summary_ids: Optional[List[UUID]] = None,
    ):
        """Execute the generation job in the background."""
        interviewer_id: Optional[UUID] = None
        interviewer_profile_version: Optional[int] = None
        try:
            async with get_postgres_session() as session:
                repo = SalesAgentRepository(session)

                # Update status to generating
                await repo.update_generation_status(
                    organization_id,
                    "generating",
                    started_at=datetime.now(timezone.utc)
                )
                await session.commit()

                # Load onboarding context first so prompt-refresh runs can stay
                # lightweight and avoid broad company rediscovery.
                interviewer_context, interviewer_id, interviewer_profile_version = await self._gather_interviewer_context(
                    organization_id=organization_id,
                    session=session,
                )
                existing_agent = await repo.get_by_organization_id(organization_id)
                interviewer = None
                apply_scope_fields = None

                # Update interviewer status if one was found
                if interviewer_id:
                    try:
                        from db.repositories.onboarding_repository import OnboardingRepository
                        onboarding_repo = OnboardingRepository(session)
                        interviewer = await onboarding_repo.get_interviewer_by_id(interviewer_id)
                        await onboarding_repo.update_interviewer(
                            interviewer_id,
                            config_generation_status="generating",
                            prompt_status="regenerating",
                        )
                        await session.commit()
                    except Exception as e:
                        logger.warning(f"Failed to set interviewer generating status: {e}")

                if interviewer is not None:
                    try:
                        apply_scope_fields = self._resolve_prompt_refresh_apply_scope(
                            interviewer=interviewer,
                            existing_agent=existing_agent,
                        )
                    except Exception as scope_error:
                        logger.warning(
                            "Org %s: Failed to resolve prompt refresh apply scope: %s",
                            organization_id,
                            describe_exception(scope_error),
                        )

                prompt_refresh_mode = apply_scope_fields is not None
                if prompt_refresh_mode:
                    logger.info(
                        "Org %s: Running lightweight prompt refresh for fields=%s",
                        organization_id,
                        sorted(apply_scope_fields),
                    )
                    generated_config, token_usage = await self._generate_prompt_refresh_patch(
                        company_website_url=company_website_url,
                        interviewer_context=interviewer_context,
                        interviewer=interviewer,
                        existing_agent=existing_agent,
                        target_fields=apply_scope_fields,
                    )
                else:
                    # Phase 1: Gather presentation context
                    logger.info(f"Org {organization_id}: Gathering presentation context")
                    presentation_text = await self._gather_presentation_context(
                        organization_id,
                        presentation_deck_id,
                        session
                    )

                    # Phase 1.5: Pre-crawl company pages for richer context
                    logger.info(f"Org {organization_id}: Pre-crawling company pages")
                    crawled_content = await self._crawl_company_pages(company_website_url)

                    # Phase 2: Generate full config with Gemini search grounding + crawled context
                    logger.info(f"Org {organization_id}: Calling Gemini with search grounding")
                    generated_config, token_usage = await self._generate_with_gemini(
                        company_website_url=company_website_url,
                        presentation_text=presentation_text,
                        crawled_content=crawled_content,
                        interviewer_context=interviewer_context,
                    )

                generated_config = self._sanitize_generated_config(generated_config)

                # Phase 3: Apply to SalesAgent
                logger.info(f"Org {organization_id}: Applying config to SalesAgent")
                await repo.update_generation_status(organization_id, "applying")
                await session.commit()

                await self._apply_to_sales_agent(
                    organization_id,
                    generated_config,
                    session,
                    apply_scope_fields=apply_scope_fields,
                )

                # Mark complete with token usage
                await repo.complete_generation(organization_id, token_usage=token_usage)
                await session.commit()

                # Best-effort: sync org-specific Langfuse prompt snapshot after config apply
                try:
                    updated_agent = await repo.get_by_organization_id(organization_id)
                    if updated_agent:
                        org_name = (
                            updated_agent.organization.name
                            if getattr(updated_agent, "organization", None)
                            else None
                        )
                        synced = await sync_sales_agent_prompt_snapshot(
                            sales_agent=updated_agent,
                            organization_name=org_name,
                            created_by_user_id=self._resolve_prompt_snapshot_created_by_user_id(
                                acting_user_id=acting_user_id,
                                sales_agent=updated_agent,
                            ),
                        )
                        if not synced:
                            logger.warning(
                                f"Org {organization_id}: Langfuse org prompt snapshot sync returned false"
                            )
                        elif attribute_to_gap_summary_ids:
                            # Auto-regen attribution writeback: the snapshot
                            # sync just inserted a fresh PromptVersionMetadata
                            # row for this org. Find it (latest version row
                            # for the org) and stamp its id onto the linked
                            # gap rows so the resolved-banner UI can render
                            # a prior→after diff modal for training-resolved
                            # gaps the same way it does for prompt-update
                            # ones. Best-effort: log and continue if the
                            # lookup or update fails — the gap stays
                            # resolved and the prompt version still exists,
                            # the UI just falls back to transcript-only.
                            try:
                                await self._attribute_prompt_version_to_gaps(
                                    session=session,
                                    organization_id=organization_id,
                                    gap_summary_ids=attribute_to_gap_summary_ids,
                                )
                            except Exception as attr_error:
                                logger.warning(
                                    "Org %s: Failed to attribute auto-regen prompt version to gaps %s: %s",
                                    organization_id,
                                    attribute_to_gap_summary_ids,
                                    describe_exception(attr_error),
                                    exc_info=True,
                                )
                except Exception as sync_error:
                    logger.warning(
                        "Org %s: Failed to sync Langfuse org prompt snapshot: %s",
                        organization_id,
                        describe_exception(sync_error),
                        exc_info=True,
                    )

                # Interviewer-specific post-processing
                if interviewer_id:
                    # Best-effort: enrich demo video segments with interview context
                    try:
                        from onboarding.services.demo_metadata_service import DemoMetadataEnrichmentService
                        enrichment_service = DemoMetadataEnrichmentService(session)
                        enrichment_result = await enrichment_service.enrich_from_interview(
                            interviewer_id=interviewer_id,
                            organization_id=organization_id,
                        )
                        logger.info(f"Demo metadata enrichment for {interviewer_id}: {enrichment_result}")
                    except Exception as enrich_err:
                        logger.warning(f"Demo metadata enrichment failed (non-blocking): {enrich_err}")

                    # Best-effort: auto-approve any review_pending segments for this org
                    try:
                        auto_approved = await self._auto_approve_pending_segments(
                            organization_id=organization_id,
                            session=session,
                        )
                        if auto_approved:
                            logger.info(
                                "Org %s: Auto-approved %d pending segments during config generation",
                                organization_id,
                                auto_approved,
                            )
                    except Exception as approve_err:
                        logger.warning(
                            "Org %s: Auto-approve pending segments failed (non-blocking): %s",
                            organization_id,
                            approve_err,
                        )

                    # Mark interviewer config generation as completed
                    try:
                        from db.repositories.onboarding_repository import OnboardingRepository
                        onboarding_repo = OnboardingRepository(session)
                        refreshed_interviewer = await onboarding_repo.get_interviewer_by_id(interviewer_id)
                        latest_profile_version = (
                            refreshed_interviewer.knowledge_profile.version
                            if refreshed_interviewer and refreshed_interviewer.knowledge_profile
                            else interviewer_profile_version
                        )
                        prompt_status = (
                            "up_to_date"
                            if latest_profile_version == interviewer_profile_version
                            else "stale"
                        )
                        prompt_summary = dict((refreshed_interviewer.prompt_impact_summary or {}) if refreshed_interviewer else {})
                        prompt_summary.update(
                            {
                                "status": prompt_status,
                                "summary": (
                                    "Prompt is up to date with canonical knowledge."
                                    if prompt_status == "up_to_date"
                                    else "Canonical knowledge changed after prompt generation began."
                                ),
                                "applied_profile_version": interviewer_profile_version,
                                "current_profile_version": latest_profile_version,
                                "resolved_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                        await onboarding_repo.update_interviewer(
                            interviewer_id,
                            config_generation_status="completed",
                            last_prompt_profile_version=interviewer_profile_version,
                            prompt_status=prompt_status,
                            prompt_impact_summary=prompt_summary,
                        )
                        await session.commit()
                    except Exception as e:
                        logger.warning(f"Failed to update interviewer completion status: {e}")

                logger.info(f"Org {organization_id}: Generation completed successfully")

        except Exception as e:
            logger.error(f"Config generation failed for org {organization_id}: {e}", exc_info=True)
            try:
                async with get_postgres_session() as session:
                    repo = SalesAgentRepository(session)
                    await repo.fail_generation(organization_id, str(e))
                    await session.commit()
            except Exception as inner_e:
                logger.error(f"Failed to mark org {organization_id} generation as failed: {inner_e}")
            if interviewer_id:
                try:
                    async with get_postgres_session() as err_session:
                        from db.repositories.onboarding_repository import OnboardingRepository
                        onboarding_repo = OnboardingRepository(err_session)
                        refreshed_interviewer = await onboarding_repo.get_interviewer_by_id(interviewer_id)
                        prompt_summary = dict((refreshed_interviewer.prompt_impact_summary or {}) if refreshed_interviewer else {})
                        prompt_summary.update(
                            {
                                "status": "stale",
                                "summary": "Prompt regeneration failed before the latest canonical knowledge could be applied.",
                                "failed_at": datetime.now(timezone.utc).isoformat(),
                                "attempted_profile_version": interviewer_profile_version,
                            }
                        )
                        await onboarding_repo.update_interviewer(
                            interviewer_id,
                            config_generation_status="failed",
                            prompt_status="stale",
                            prompt_impact_summary=prompt_summary,
                        )
                        await err_session.commit()
                except Exception as inner_e:
                    logger.error(f"Failed to mark interviewer config generation as failed: {inner_e}")

    async def _gather_presentation_context(
        self,
        organization_id: UUID,
        presentation_deck_id: Optional[UUID],
        session
    ) -> str:
        """Gather presentation slide content from database.

        When ``presentation_deck_id`` is provided, only that deck's slides
        contribute. Otherwise every active deck for the organization is
        included, truncated to :data:`MAX_SLIDES_PER_DECK` per deck so a
        single oversize deck cannot dominate the context.
        """
        from voice_pipeline.core.models import MAX_SLIDES_PER_DECK, truncate_deck_slides

        pres_repo = PresentationRepository(session)

        if presentation_deck_id:
            deck = await pres_repo.get_by_id(str(presentation_deck_id))
            if not deck:
                logger.info(f"Presentation deck {presentation_deck_id} not found")
                return ""
            slides = await pres_repo.get_slides_for_deck(deck.id, active_only=True)
            if not slides:
                logger.info(f"No active slides found for deck {deck.id}")
                return ""
            truncated = truncate_deck_slides(slides, MAX_SLIDES_PER_DECK)
            logger.info(
                "Found %d slides for deck %s (capped from %d)",
                len(truncated),
                deck.id,
                len(slides),
            )
            return format_presentation_slides(truncated)

        decks = await pres_repo.get_active_decks_for_organization(
            organization_id=organization_id,
            include_slides=True,
        )
        if not decks:
            logger.info(f"No active presentation deck found for org {organization_id}")
            return ""

        combined_slides: list = []
        for deck in decks:
            deck_slides = truncate_deck_slides(
                list(deck.slides or []), MAX_SLIDES_PER_DECK
            )
            combined_slides.extend(deck_slides)

        if not combined_slides:
            logger.info(
                f"No slides found across {len(decks)} active deck(s) for org {organization_id}"
            )
            return ""

        logger.info(
            "Found %d slide(s) across %d active deck(s) for context",
            len(combined_slides),
            len(decks),
        )
        return format_presentation_slides(combined_slides)

    async def _crawl_company_pages(self, company_website_url: str) -> str:
        """
        Pre-crawl key company subpages to extract raw text content.

        This is the first pass of the two-pass approach. We use Gemini's
        URL Context tool to read specific pages and extract their text,
        which is then injected into the main generation prompt for
        much better data extraction.

        Returns:
            Formatted string with all crawled page content.
        """
        from services.gemini_service import GeminiService

        # Extract domain from URL
        parsed = urlparse(company_website_url if company_website_url.startswith("http") else f"https://{company_website_url}")
        domain = parsed.netloc or parsed.path

        try:
            gemini = GeminiService()
            crawled_pages = await asyncio.to_thread(gemini.crawl_company_pages, domain)

            # Format crawled content into a readable block
            sections = []
            for label, content in crawled_pages.items():
                if content:  # Only include pages with content
                    sections.append(f"### Page: {label} ({domain}/{label if label != 'homepage' else ''})\n{content}")

            if not sections:
                logger.info(f"No pages successfully crawled for {domain}")
                return ""

            result = "\n\n---\n\n".join(sections)
            logger.info(f"Pre-crawled {len(sections)} pages for {domain} ({len(result)} chars total)")
            return result

        except Exception as e:
            logger.warning(f"Page crawling failed for {company_website_url}: {e}")
            return ""

    async def _generate_with_gemini(
        self,
        company_website_url: str,
        presentation_text: str,
        crawled_content: str = "",
        interviewer_context: str = "",
    ) -> tuple[Dict[str, str], Optional[Dict[str, Any]]]:
        """
        Single Gemini call with search grounding and structured output.

        Uses Gemini's built-in Google Search tool for real-time company research
        and structured output to guarantee valid JSON. Pre-crawled page content
        is injected as additional context for better accuracy.

        Returns:
            Tuple of (generated_config, token_usage)
        """
        prompt = build_generation_prompt(
            company_website_url=company_website_url,
            presentation_text=presentation_text,
            crawled_content=crawled_content,
            interviewer_context=interviewer_context,
        )

        logger.info(f"Calling Gemini model {self.model} with search grounding and structured output")

        try:
            # Run blocking SDK call in thread pool to avoid blocking event loop
            response = await asyncio.to_thread(
                self.client.models.generate_content,
                model=self.model,
                contents=prompt,
                config=GenerateContentConfig(
                    tools=[Tool(google_search=GoogleSearch())],
                    response_mime_type="application/json",
                    response_schema=GeneratedSalesAgentConfig,
                )
            )

            response_text = response.text
            logger.info(f"Received response from Gemini ({len(response_text)} chars)")

            # Extract token usage from response
            token_usage = None
            if response.usage_metadata:
                token_usage = {
                    "prompt_token_count": response.usage_metadata.prompt_token_count,
                    "candidates_token_count": response.usage_metadata.candidates_token_count,
                    "total_token_count": response.usage_metadata.total_token_count,
                }
                logger.info(f"Token usage: {token_usage['total_token_count']} total tokens")

            # Parse and validate with Pydantic (guaranteed valid JSON from structured output)
            config = GeneratedSalesAgentConfig.model_validate_json(response_text)
            logger.info(f"Successfully parsed config with {len(config.model_fields)} fields")

            # Trace to Langfuse
            trace_generation(
                name="sales-agent-config-generation",
                model=self.model,
                input={
                    "company_website_url": company_website_url,
                    "has_presentation": bool(presentation_text),
                    "has_interviewer_context": bool(interviewer_context),
                },
                output={
                    "agent_name": config.agent_name,
                    "num_fields": len(config.model_fields),
                },
                usage=token_usage,
                metadata={
                    "company_website_url": company_website_url,
                    "has_interviewer_context": bool(interviewer_context),
                },
            )

            return config.model_dump(), token_usage

        except Exception as e:
            logger.error(f"Gemini API call failed: {e}")
            # Trace failure
            trace_generation(
                name="sales-agent-config-generation",
                model=self.model,
                input={"company_website_url": company_website_url},
                output={"error": str(e)},
                level="ERROR",
            )
            raise

    async def _apply_to_sales_agent(
        self,
        organization_id: UUID,
        generated_config: Dict[str, str],
        session,
        apply_scope_fields: Optional[set[str]] = None,
    ) -> None:
        """Apply generated config to SalesAgent."""
        repo = SalesAgentRepository(session)
        agent = await repo.get_by_organization_id(organization_id)

        # Filter to only valid SalesAgent fields
        update_data = {
            k: v for k, v in generated_config.items()
            if k in self.SALES_AGENT_FIELDS and v is not None
        }

        if agent and apply_scope_fields is not None:
            update_data = {
                key: value
                for key, value in update_data.items()
                if key in apply_scope_fields
            }
            if not update_data:
                logger.info(
                    "Org %s: Prompt refresh produced no editable field changes within scope %s",
                    organization_id,
                    sorted(apply_scope_fields),
                )
                return

        org_repo = OrganizationRepository(session)
        organization = await org_repo.get_by_id(organization_id)
        org_name = organization.name if organization and organization.name else "Sales Agent"
        block_state = self._build_prompt_block_state(
            agent=agent,
            update_data=update_data,
            organization_name=organization.name if organization else None,
            merge_prompt_blocks=bool(agent and apply_scope_fields is not None),
        )
        if block_state:
            update_data.update(block_state)

        if agent:
            # Scoped onboarding refreshes should only patch explicitly allowed
            # company/hybrid fields and must not rewrite the agent name.
            if apply_scope_fields is None or "agent_name" in update_data:
                agent_name = update_data.get('agent_name', 'AI Sales Agent')
                update_data['name'] = f"{org_name} {agent_name}"

            logger.info(f"Updating SalesAgent {agent.id} with {len(update_data)} fields")
            await repo.update_agent(agent.id, **update_data)
        else:
            # This shouldn't happen since start_generation creates the agent, but handle it
            agent_name = update_data.get('agent_name', 'AI Sales Agent')
            logger.info(f"Creating new SalesAgent for org {organization_id} with {len(update_data)} fields")
            await repo.create_agent(
                organization_id=organization_id,
                name=f"{org_name} {agent_name}",
                **update_data
            )

    @staticmethod
    def _build_prompt_block_state(
        *,
        agent,
        update_data: Dict[str, Any],
        organization_name: Optional[str],
        merge_prompt_blocks: bool = False,
    ) -> Dict[str, Any]:
        company_prompt_body = update_data.get("company_prompt_body")
        tools_policy_prompt = update_data.get("tools_policy_prompt")
        existing_company_prompt_body = getattr(agent, "company_prompt_body", "") if agent is not None else ""
        existing_tools_policy_prompt = getattr(agent, "tools_policy_prompt", "") if agent is not None else ""
        if (
            isinstance(company_prompt_body, str)
            or isinstance(tools_policy_prompt, str)
        ):
            incoming_company_prompt_body = (
                company_prompt_body.strip()
                if isinstance(company_prompt_body, str) and company_prompt_body.strip()
                else ""
            )
            incoming_tools_policy_prompt = (
                tools_policy_prompt.strip()
                if isinstance(tools_policy_prompt, str) and tools_policy_prompt.strip()
                else ""
            )
            final_company_prompt_body = (
                SalesAgentConfigGeneratorService._merge_prompt_block_sections(
                    existing_text=(existing_company_prompt_body or "").strip(),
                    updated_text=incoming_company_prompt_body,
                )
                if merge_prompt_blocks and incoming_company_prompt_body
                else incoming_company_prompt_body or (existing_company_prompt_body or "").strip()
            )
            final_tools_policy_prompt = (
                SalesAgentConfigGeneratorService._merge_prompt_block_sections(
                    existing_text=(existing_tools_policy_prompt or "").strip(),
                    updated_text=incoming_tools_policy_prompt,
                )
                if merge_prompt_blocks and incoming_tools_policy_prompt
                else incoming_tools_policy_prompt if isinstance(tools_policy_prompt, str)
                else (existing_tools_policy_prompt or "").strip()
            )
            return {
                "company_prompt_body": final_company_prompt_body,
                "tools_policy_prompt": final_tools_policy_prompt,
                "prompt_block_migration_metadata": build_prompt_block_migration_metadata(
                    source_prompt_name="config_generation_service",
                    source_prompt_version="generated",
                    source_label="generated",
                    source_kind="config_generation",
                    company_prompt_body=final_company_prompt_body,
                    tools_policy_prompt=final_tools_policy_prompt,
                    validation_passed=None,
                ),
            }

        return {}

    @classmethod
    def _normalize_prompt_section_header(cls, header: str) -> str:
        match = cls.PROMPT_SECTION_HEADER_RE.match(header or "")
        value = match.group(1) if match else header
        return re.sub(r"\s+", " ", (value or "").strip()).upper()

    @classmethod
    def _split_prompt_block_sections(
        cls,
        text: str,
    ) -> tuple[str, list[tuple[str, str]]]:
        stripped_text = (text or "").strip()
        if not stripped_text:
            return "", []

        prefix_lines: list[str] = []
        sections: list[tuple[str, str]] = []
        current_header: Optional[str] = None
        current_lines: list[str] = []

        for raw_line in stripped_text.splitlines():
            if cls.PROMPT_SECTION_HEADER_RE.match(raw_line):
                if current_header is not None:
                    sections.append((current_header, "\n".join(current_lines).strip()))
                elif current_lines:
                    prefix_lines = current_lines[:]
                current_header = raw_line.strip()
                current_lines = [raw_line.strip()]
                continue
            current_lines.append(raw_line)

        if current_header is not None:
            sections.append((current_header, "\n".join(current_lines).strip()))
        elif current_lines:
            prefix_lines = current_lines[:]

        return "\n".join(prefix_lines).strip(), sections

    @classmethod
    def _merge_prompt_block_sections(
        cls,
        *,
        existing_text: str,
        updated_text: str,
    ) -> str:
        existing_clean = (existing_text or "").strip()
        updated_clean = (updated_text or "").strip()
        if not existing_clean:
            return updated_clean
        if not updated_clean:
            return existing_clean

        existing_prefix, existing_sections = cls._split_prompt_block_sections(existing_clean)
        updated_prefix, updated_sections = cls._split_prompt_block_sections(updated_clean)
        if not existing_sections or not updated_sections:
            return updated_clean

        updated_by_header = {
            cls._normalize_prompt_section_header(header): body
            for header, body in updated_sections
        }
        used_headers: set[str] = set()
        merged_sections: list[str] = []

        for header, body in existing_sections:
            normalized_header = cls._normalize_prompt_section_header(header)
            replacement = updated_by_header.get(normalized_header)
            if replacement:
                merged_sections.append(replacement)
                used_headers.add(normalized_header)
            else:
                merged_sections.append(body)

        for header, body in updated_sections:
            normalized_header = cls._normalize_prompt_section_header(header)
            if normalized_header not in used_headers:
                merged_sections.append(body)

        merged_parts = []
        merged_prefix = updated_prefix or existing_prefix
        if merged_prefix:
            merged_parts.append(merged_prefix)
        merged_parts.extend(part for part in merged_sections if part.strip())
        return "\n\n".join(merged_parts).strip()

    async def _attribute_prompt_version_to_gaps(
        self,
        *,
        session,
        organization_id: UUID,
        gap_summary_ids: List[UUID],
    ) -> None:
        """Stamp the just-created prompt version's id onto linked gap rows.

        Called after a successful auto-regen + Langfuse snapshot sync (which
        inserted a fresh ``PromptVersionMetadata`` row for the org). Looks up
        the latest version row for the org — guaranteed to be the one we just
        produced because the sync runs synchronously inside this background
        task — and writes its id to ``auto_regen_prompt_version_id`` on every
        gap in ``gap_summary_ids`` that's scoped to the same org.

        Best-effort: any failure is propagated to the caller (which logs +
        suppresses) so a writeback hiccup never breaks the regen flow.
        """
        if not gap_summary_ids:
            return

        from db.models.prompt_version_metadata import PromptVersionMetadata
        from db.models.knowledge_gap import KnowledgeGapSummary
        from sqlalchemy import desc, select, update

        # Find the most recently-created version row for this org. The
        # snapshot sync just inserted one, so this should be it.
        latest_version_result = await session.execute(
            select(PromptVersionMetadata.id)
            .where(PromptVersionMetadata.organization_id == organization_id)
            .order_by(desc(PromptVersionMetadata.created_at))
            .limit(1)
        )
        version_id = latest_version_result.scalar_one_or_none()
        if version_id is None:
            logger.warning(
                "Org %s: No PromptVersionMetadata row found to attribute "
                "auto-regen to gaps %s; skipping writeback",
                organization_id,
                gap_summary_ids,
            )
            return

        # Update only gaps that belong to this org as a defense-in-depth
        # tenancy check, even though the caller already scoped them.
        await session.execute(
            update(KnowledgeGapSummary)
            .where(
                KnowledgeGapSummary.id.in_(gap_summary_ids),
                KnowledgeGapSummary.organization_id == organization_id,
            )
            .values(auto_regen_prompt_version_id=version_id)
        )
        await session.commit()
        logger.info(
            "Org %s: Attributed auto-regen prompt version %s to %d gap(s)",
            organization_id,
            version_id,
            len(gap_summary_ids),
        )

    @staticmethod
    def _resolve_prompt_snapshot_created_by_user_id(
        *,
        acting_user_id: Optional[UUID],
        sales_agent,
    ) -> Optional[str]:
        if acting_user_id is not None:
            return str(acting_user_id)
        created_by_user_id = getattr(sales_agent, "created_by_user_id", None)
        if created_by_user_id is not None:
            return str(created_by_user_id)
        return None

    def _build_prompt_refresh_field_model(self, target_fields: set[str]) -> type[BaseModel]:
        """Create a strict structured-output model for prompt refresh patches."""
        model_fields: Dict[str, tuple[Any, Field]] = {}
        for field_name in sorted(target_fields):
            source_field = GeneratedSalesAgentConfig.model_fields.get(field_name)
            description = (
                source_field.description
                if source_field and source_field.description
                else f"Updated value for {field_name}"
            )
            model_fields[field_name] = (
                Optional[str],
                Field(
                    default=None,
                    description=description
                    + ". Return null when the canonical onboarding knowledge does not justify changing this field."
                ),
            )
        return create_model(self.PROMPT_REFRESH_MODEL_NAME, **model_fields)

    @staticmethod
    def _serialize_agent_fields(existing_agent, target_fields: set[str]) -> Dict[str, Any]:
        """Capture current values for targeted fields to guide incremental updates."""
        if not existing_agent:
            return {}
        current_values: Dict[str, Any] = {}
        for field_name in sorted(target_fields):
            value = getattr(existing_agent, field_name, None)
            if value is None:
                continue
            current_values[field_name] = value
        return current_values

    async def _generate_prompt_refresh_patch(
        self,
        *,
        company_website_url: str,
        interviewer_context: str,
        interviewer,
        existing_agent,
        target_fields: Optional[set[str]],
    ) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """
        Generate only the prompt-editable fields impacted by new canonical knowledge.

        This path intentionally avoids broad recrawling and full config generation.
        """
        if target_fields is None:
            raise ValueError("target_fields is required for prompt refresh generation")
        if not target_fields:
            logger.info("Prompt refresh requested with no editable impacted fields; skipping model call")
            return {}, None

        patch_model = self._build_prompt_refresh_field_model(target_fields)
        current_values = self._serialize_agent_fields(existing_agent, target_fields)
        impact_summary = (getattr(interviewer, "prompt_impact_summary", None) or {}) if interviewer else {}
        impact_lines = []
        if isinstance(impact_summary, dict):
            summary = impact_summary.get("summary")
            if summary:
                impact_lines.append(f"- Summary: {summary}")
            for detail in impact_summary.get("changed_domains", []) or []:
                if not isinstance(detail, dict):
                    continue
                label = detail.get("label") or detail.get("domain") or "Unknown"
                reason = detail.get("reason") or detail.get("detail") or ""
                impact_lines.append(f"- {label}: {reason}".rstrip(": "))

        prompt = (
            "You are updating an existing Hobbes sales-agent configuration after new onboarding knowledge "
            "was confirmed through the training interviewer.\n\n"
            "Your task is to update ONLY the requested fields. Do not infer changes to unrelated fields.\n"
            "Use the canonical onboarding knowledge as the primary source of truth.\n"
            "Do not re-research the company or rewrite the whole config.\n"
            "If a field should not change, return null for that field.\n\n"
            "For prompt text fields, prefer revising the existing matching `##` section when it already covers the topic.\n"
            "Only add a new `##` section when the new canonical knowledge introduces a genuinely new topic with no natural existing home.\n"
            "If you are updating factual guidance such as pricing, quotas, limits, integrations, FAQ answers, or competitor notes, modify the existing section in place instead of appending duplicate headings.\n\n"
            f"Company website: {company_website_url}\n"
            f"Target fields: {', '.join(sorted(target_fields))}\n\n"
            "## Prompt Impact\n"
            + ("\n".join(impact_lines) if impact_lines else "- Canonical knowledge changed in the targeted sections.")
            + "\n\n## Current Field Values\n"
            + json.dumps(current_values, indent=2, ensure_ascii=True)
            + "\n\n## Canonical Onboarding Knowledge (High Priority)\n"
            + (interviewer_context or "No interviewer context available.")
            + "\n\nReturn valid JSON for the target fields only."
        )

        logger.info(
            "Calling Gemini model %s for prompt refresh patch generation (fields=%s)",
            self.model,
            sorted(target_fields),
        )

        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=prompt,
            config=GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=patch_model,
            ),
        )

        response_text = response.text or "{}"
        patch = patch_model.model_validate_json(response_text).model_dump(exclude_none=True)
        logger.info(
            "Received prompt refresh patch for %d fields (%s)",
            len(patch),
            ", ".join(sorted(patch.keys())) if patch else "no changes",
        )

        token_usage = None
        if response.usage_metadata:
            token_usage = {
                "prompt_token_count": response.usage_metadata.prompt_token_count,
                "candidates_token_count": response.usage_metadata.candidates_token_count,
                "total_token_count": response.usage_metadata.total_token_count,
            }

        trace_generation(
            name="sales-agent-prompt-refresh",
            model=self.model,
            input={
                "company_website_url": company_website_url,
                "target_fields": sorted(target_fields),
                "has_interviewer_context": bool(interviewer_context),
            },
            output={
                "updated_fields": sorted(patch.keys()),
            },
            usage=token_usage,
            metadata={
                "target_fields": sorted(target_fields),
                "interviewer_id": str(getattr(interviewer, "id", "")) or None,
            },
        )

        return patch, token_usage

    @classmethod
    def _resolve_prompt_refresh_apply_scope(
        cls,
        *,
        interviewer,
        existing_agent,
    ) -> Optional[set[str]]:
        """
        Limit doc-driven prompt refreshes to editable company/hybrid fields only.

        Returns:
            - `None` when full generation/apply should proceed
            - a concrete field set when an existing agent should receive a scoped patch
        """
        if not interviewer or not existing_agent:
            return None

        prompt_status = str(getattr(interviewer, "prompt_status", "") or "").lower()
        if prompt_status not in {"stale", "regenerating"}:
            return None

        prompt_impact_summary = getattr(interviewer, "prompt_impact_summary", None) or {}
        impacted_fields = prompt_impact_summary.get("impacted_prompt_fields") or []
        if not impacted_fields:
            return set()

        return {
            str(field)
            for field in impacted_fields
            if str(field) in cls.PROMPT_REFRESH_EDITABLE_FIELDS
        }

    async def _auto_approve_pending_segments(
        self,
        organization_id: UUID,
        session,
    ) -> int:
        """
        Auto-approve all review_pending segments for an organization during config generation.

        When config generation runs, any segments that were generated but not yet reviewed
        are automatically approved into the prompt-facing segment catalog. This removes
        the manual review gate for the initial setup flow (record demo → interviewer →
        generate config → segments available).

        Returns the number of segments that were auto-approved.
        """
        from db.repositories.video_segment_repository import VideoSegmentRepository
        from voice_pipeline.services.prompt_review_service import (
            PROMPT_REVIEW_STATUS_PENDING,
            PROMPT_REVIEW_STATUS_APPROVED,
            get_prompt_review,
            merge_prompt_review,
        )

        segment_repo = VideoSegmentRepository(session)
        segments = await segment_repo.get_all_for_organization(organization_id)

        auto_approved_count = 0
        for segment in segments:
            review = get_prompt_review(segment.custom_metadata)
            if not review or review.get("status") != PROMPT_REVIEW_STATUS_PENDING:
                continue

            updated_review = dict(review)
            updated_review.update({
                "status": PROMPT_REVIEW_STATUS_APPROVED,
                "review_decision": "approve",
                "reviewed_by": "system:config_generation",
                "reviewed_at": datetime.now(timezone.utc).isoformat(),
                "auto_approved": True,
            })
            updated_custom_metadata = merge_prompt_review(
                segment.custom_metadata,
                updated_review,
            )
            await segment_repo.update_segment(
                segment.id,
                commit=False,
                custom_metadata=updated_custom_metadata,
            )
            auto_approved_count += 1

        if auto_approved_count:
            await session.commit()

            # Trigger prompt snapshot sync so the segment catalog is included
            # in the runtime prompt immediately.
            try:
                from video_segmentation.segmentation_router_support import trigger_prompt_snapshot_sync
                trigger_prompt_snapshot_sync(logger, organization_id)
            except Exception as sync_err:
                logger.warning(
                    "Org %s: Failed to trigger prompt snapshot sync after auto-approve: %s",
                    organization_id,
                    sync_err,
                )

        return auto_approved_count

    async def get_job_status(
        self,
        organization_id: UUID,
        session
    ) -> Optional[Dict[str, Any]]:
        """
        Get the current status of a generation job.

        Note: job_id is now organization_id since we track generation on the sales_agents table.
        """
        repo = SalesAgentRepository(session)
        agent = await repo.get_by_organization_id(organization_id)

        if not agent:
            return None

        return {
            "job_id": str(organization_id),  # Keep job_id for API compatibility
            "status": agent.generation_status,
            "company_website_url": agent.generation_input_url,
            "error_message": agent.generation_error_message,
            "started_at": agent.generation_started_at.isoformat() if agent.generation_started_at else None,
            "completed_at": agent.generation_completed_at.isoformat() if agent.generation_completed_at else None,
            "created_at": agent.created_at.isoformat() if agent.created_at else None,
        }
