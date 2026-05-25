"""
Service for integrating sales agent configuration into phone agent system prompts.

Uses a block-based prompt model:
- org-specific Langfuse prompt snapshots are the served runtime source of truth
- generic fallback composes Hobbes + company + tools blocks
- runtime asset sections are appended last

Prompt Source Priority:
1. Org-specific Langfuse snapshot (if configured and present)
2. Block-composed fallback using global Langfuse blocks when available
3. Local block-based fallback when Langfuse is unavailable
"""
import asyncio
import logging
from typing import Optional
from uuid import UUID

from common.error_utils import describe_exception
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.organization_pronunciation_library_repository import (
    OrganizationPronunciationLibraryRepository,
)
from db.repositories.presentation_repository import PresentationRepository
from db.models.sales_agent import SalesAgent
from db.repositories.sales_agent_repository import SalesAgentRepository
from db.postgres.postgres_session import get_postgres_session, get_postgres_read_session
from voice_pipeline.core.models import VisitorCompanyContext
from voice_pipeline.prompts import (
    PromptConfig,
)
from voice_pipeline.services.search.local_video_search_service import LocalVideoSearchService
from services.langfuse_service import (
    get_compiled_org_sales_agent_prompt,
    get_individual_prompt,
    is_langfuse_available,
    upsert_org_sales_agent_prompt_snapshot,
)
from voice_pipeline.services.sales_agent import (
    _apply_prompt_capability_constraints,
    build_company_editable_prompt_block,
    _build_langfuse_prompt_variables,
    _build_langfuse_section_overrides,  # still used by tests via this module
    _build_runtime_documentation_catalog_section,
    _build_runtime_presentation_section,
    _build_runtime_segment_catalog_section,
    build_hobbes_proprietary_prompt_block,
    build_tools_policy_prompt_block,
    ensure_scope_boundaries_in_hobbes_block,
    _load_existing_org_prompt_text,
    _strip_runtime_sections,
)

logger = logging.getLogger(__name__)

def build_prompt_config(
    sales_agent: Optional[SalesAgent],
    organization_name: Optional[str] = None
) -> PromptConfig:
    """
    Build a PromptConfig from sales agent database fields.

    Args:
        sales_agent: Sales agent configuration (if available)
        organization_name: Organization name fallback

    Returns:
        PromptConfig with values from DB or defaults
    """
    if not sales_agent:
        return PromptConfig(
            company_name=organization_name or "Hobbes"
        )

    def _value(field: str, default=None):
        return getattr(sales_agent, field, default)

    return PromptConfig(
        # Identity fields with fallbacks
        agent_name=_value("agent_name") or "Hobbes",
        # Prefer organization.name as the source of truth for company display name.
        company_name=organization_name or _value("company_name") or "Hobbes",
        contact_email=_value("contact_email") or "team@hihobbes.com",
        conversation_control_mode=_value("conversation_control_mode") or "balanced",

        # Active structured business fields
        calendar_link=_value("calendar_link"),

        # Structured business context (auto-populated via research/onboarding)
        pricing_summary=_value("pricing_summary"),
        pricing_disclosure_status=_value("pricing_disclosure_status"),
        competitor_positioning=_value("competitor_positioning"),
        icp_criteria=_value("icp_criteria"),
        features=_value("features"),
        use_cases=_value("use_cases"),
        partners=_value("partners"),
        clients=_value("clients"),
        privacy_compliance=_value("privacy_compliance"),
    )


async def get_sales_agent_for_org(organization_id: str) -> Optional[SalesAgent]:
    """
    Fetch the sales agent configuration for an organization.

    Args:
        organization_id: Organization UUID string

    Returns:
        SalesAgent model if found and active, None otherwise
    """
    try:
        org_uuid = UUID(organization_id)

        async with get_postgres_read_session() as session:
            repo = SalesAgentRepository(session)
            agent = await repo.get_by_organization_id(org_uuid)

            # Only return if agent is active
            if agent and agent.is_active:
                return agent

            return None

    except Exception as e:
        logger.warning(f"Failed to fetch sales agent for org {organization_id}: {e}")
        return None


async def get_organization_name_for_org(organization_id: str) -> Optional[str]:
    """
    Fetch organization display name for an org UUID.

    Args:
        organization_id: Organization UUID string

    Returns:
        Organization name if found, otherwise None.
    """
    try:
        org_uuid = UUID(organization_id)
    except (ValueError, TypeError):
        return None

    try:
        async with get_postgres_read_session() as session:
            repo = OrganizationRepository(session)
            organization = await repo.get_by_id(org_uuid)
            if organization and organization.name:
                return organization.name
            return None
    except Exception as e:
        logger.warning("Failed to fetch organization name for org %s: %s", organization_id, e)
        return None


async def get_org_pronunciation_state(organization_id: str) -> tuple[Optional[str], Optional[str]]:
    """
    Fetch pronunciation dictionary configuration for an organization.

    Returns:
        Tuple of (cartesia_dict_id, cache_version_marker)
    """
    try:
        org_uuid = UUID(organization_id)
    except (ValueError, TypeError):
        return None, None

    try:
        async with get_postgres_read_session() as session:
            repo = OrganizationPronunciationLibraryRepository(session)
            record = await repo.get_by_organization_id(org_uuid)
            if not record:
                return None, None

            dict_id = record.cartesia_dict_id.strip() if isinstance(record.cartesia_dict_id, str) else None
            if not dict_id:
                return None, None

            version_marker = record.updated_at.isoformat() if record.updated_at else dict_id
            return dict_id, version_marker
    except Exception as e:
        logger.warning("Failed to fetch pronunciation library for org %s: %s", organization_id, e)
        return None, None



def _compose_prompt_blocks(
    *parts: Optional[str],
) -> str:
    return "\n\n".join(
        part.strip()
        for part in parts
        if isinstance(part, str) and part.strip()
    )


def _requires_local_capability_aware_blocks(
    sales_agent: Optional[SalesAgent],
) -> bool:
    if not sales_agent:
        return False

    include_video_tools = bool(getattr(sales_agent, "use_all_videos", True))
    include_slides = bool(getattr(sales_agent, "use_active_deck", True))
    include_documentation = bool(getattr(sales_agent, "use_documentation", False))
    return not (include_video_tools and include_slides and not include_documentation)


def _build_local_block_prompt(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
) -> str:
    prompt_text = _compose_prompt_blocks(
        build_hobbes_proprietary_prompt_block(config, sales_agent),
        build_company_editable_prompt_block(config, sales_agent),
        build_tools_policy_prompt_block(config, sales_agent),
    )
    return _apply_prompt_capability_constraints(prompt_text, sales_agent)


def _build_tools_policy_block_from_langfuse_or_local(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
    *,
    langfuse_label: str,
) -> tuple[str, Optional[object], str]:
    stored_tools_policy_prompt = (
        (getattr(sales_agent, "tools_policy_prompt", None) or "").strip()
        if sales_agent
        else ""
    )
    if stored_tools_policy_prompt:
        logger.info("Using stored DB tools policy block for org-specific prompt composition")
        return build_tools_policy_prompt_block(config, sales_agent), None, "db"

    if _requires_local_capability_aware_blocks(sales_agent):
        logger.info("Using local capability-aware tools policy block")
        return build_tools_policy_prompt_block(config, sales_agent), None, "local"

    tools_prompt, prompt_obj = get_individual_prompt(
        "get_tools_action_policy_section",
        agent_name=config.agent_name,
        company_name=config.company_name,
        contact_email=config.contact_email,
        label=langfuse_label,
    )
    if tools_prompt:
        documentation_instructions = (
            (getattr(sales_agent, "documentation_instructions", None) or "").strip()
            if sales_agent
            else ""
        )
        if documentation_instructions:
            tools_prompt = _compose_prompt_blocks(
                tools_prompt,
                f"## DOCUMENTATION USAGE PREFERENCES\n\n{documentation_instructions}",
            )
        return tools_prompt, prompt_obj, "langfuse"

    logger.warning(
        "Global Langfuse tools policy block missing; falling back to local tools policy composition"
    )
    return build_tools_policy_prompt_block(config, sales_agent), None, "local"


def _build_block_based_prompt(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
    *,
    langfuse_label: str,
    use_langfuse: bool,
) -> tuple[str, Optional[object]]:
    hobbes_prompt_obj = None
    hobbes_prompt = None

    if use_langfuse and is_langfuse_available() and not _requires_local_capability_aware_blocks(sales_agent):
        hobbes_prompt, hobbes_prompt_obj = get_individual_prompt(
            "get_hobbes_proprietary_section",
            agent_name=config.agent_name,
            company_name=config.company_name,
            contact_email=config.contact_email,
            label=langfuse_label,
        )

    if not hobbes_prompt:
        hobbes_prompt = build_hobbes_proprietary_prompt_block(config, sales_agent)
        hobbes_prompt_obj = None
        hobbes_source = "local"
    else:
        hobbes_prompt = ensure_scope_boundaries_in_hobbes_block(hobbes_prompt)
        hobbes_source = "langfuse"

    tools_prompt, tools_prompt_obj, tools_source = _build_tools_policy_block_from_langfuse_or_local(
        sales_agent,
        config,
        langfuse_label=langfuse_label,
    )
    company_prompt = build_company_editable_prompt_block(config, sales_agent)

    prompt_text = _compose_prompt_blocks(
        hobbes_prompt,
        company_prompt,
        tools_prompt,
    )
    prompt_text = _apply_prompt_capability_constraints(prompt_text, sales_agent)

    logger.info(
        "Composed block-based prompt using hobbes_source=%s tools_source=%s",
        hobbes_source,
        tools_source,
    )
    return prompt_text, hobbes_prompt_obj or tools_prompt_obj


async def sync_sales_agent_prompt_snapshot(
    sales_agent: Optional[SalesAgent],
    organization_name: Optional[str] = None,
    langfuse_label: str = "production",
    created_by_user_id: Optional[str] = None,
    created_by: Optional[str] = None,
    summary: Optional[str] = None,
    full_summary: Optional[str] = None,
    include_runtime_presentation_section: bool = True,
    include_runtime_documentation_catalog: bool = True,
    include_runtime_segment_catalog: bool = True,
    runtime_sections_only: bool = False,
) -> bool:
    """Build and upsert an org-specific prompt snapshot into Langfuse.

    When *runtime_sections_only* is True the base (non-runtime) portion of the
    existing org prompt snapshot is preserved and only the runtime-appended
    sections (presentation deck, video segment catalog, documentation catalog)
    are rebuilt.  This prevents unrelated prompt fields from being overridden
    when, for example, slides are added to an organization.
    """
    if not sales_agent or not sales_agent.organization_id:
        return False

    try:
        config = build_prompt_config(sales_agent, organization_name)

        if runtime_sections_only:
            # Load existing org prompt and preserve everything except runtime
            # sections which will be freshly rebuilt below.
            existing_text = await asyncio.to_thread(
                _load_existing_org_prompt_text,
                sales_agent.organization_id,
                config.company_name,
                langfuse_label,
            )
            if existing_text:
                prompt_text = _strip_runtime_sections(existing_text)
                logger.info(
                    "Runtime-sections-only sync: preserving base prompt for org %s",
                    sales_agent.organization_id,
                )
            else:
                # No existing snapshot — fall back to full rebuild so the
                # snapshot is created for the first time.
                logger.info(
                    "No existing org prompt snapshot for org %s; falling back to full rebuild",
                    sales_agent.organization_id,
                )
                prompt_text, _ = build_prompt_from_langfuse_or_local(
                    sales_agent=sales_agent,
                    organization_name=organization_name,
                    use_langfuse=True,
                    langfuse_label=langfuse_label,
                    prefer_org_prompt=False,
                )
        else:
            prompt_text, _ = build_prompt_from_langfuse_or_local(
                sales_agent=sales_agent,
                organization_name=organization_name,
                use_langfuse=True,
                langfuse_label=langfuse_label,
                prefer_org_prompt=False,
            )

        if include_runtime_presentation_section:
            try:
                presentation_section = await _build_runtime_presentation_section(
                    sales_agent=sales_agent,
                    config=config,
                )
                if presentation_section:
                    prompt_text = f"{prompt_text}\n\n{presentation_section}"
            except Exception as presentation_error:
                logger.warning(
                    "Failed to append runtime presentation section for org %s: %s",
                    getattr(sales_agent, "organization_id", None),
                    presentation_error,
                )

        if include_runtime_documentation_catalog:
            try:
                documentation_catalog_section = await _build_runtime_documentation_catalog_section(
                    sales_agent=sales_agent,
                )
                if documentation_catalog_section:
                    prompt_text = f"{prompt_text}\n\n{documentation_catalog_section}"
            except Exception as docs_error:
                logger.warning(
                    "Failed to append runtime documentation catalog for org %s: %s",
                    getattr(sales_agent, "organization_id", None),
                    describe_exception(docs_error),
                )

        if include_runtime_segment_catalog:
            try:
                segment_catalog_section = await _build_runtime_segment_catalog_section(
                    sales_agent=sales_agent,
                    config=config,
                )
                if segment_catalog_section:
                    prompt_text = f"{prompt_text}\n\n{segment_catalog_section}"
            except Exception as segment_error:
                logger.warning(
                    "Failed to append runtime segment catalog for org %s: %s",
                    getattr(sales_agent, "organization_id", None),
                    describe_exception(segment_error),
                )

        return await upsert_org_sales_agent_prompt_snapshot(
            organization_id=str(sales_agent.organization_id),
            prompt_text=prompt_text,
            company_name=config.company_name,
            label=langfuse_label,
            created_by_user_id=created_by_user_id,
            created_by=created_by,
            summary=summary,
            full_summary=full_summary,
        )
    except Exception as e:
        logger.warning(
            "Failed to sync org prompt snapshot for org %s: %s",
            getattr(sales_agent, "organization_id", None),
            describe_exception(e),
            exc_info=True,
        )
        return False


async def sync_sales_agent_prompt_snapshot_for_org_id(
    organization_id: str | UUID,
    langfuse_label: str = "production",
    runtime_sections_only: bool = False,
) -> bool:
    """Sync org-specific prompt snapshot using current SalesAgent + runtime segment catalog.

    When *runtime_sections_only* is True, only the runtime-appended sections
    (presentation deck, video segments, documentation catalog) are rebuilt while
    all other prompt fields are preserved from the existing snapshot.  Use this
    when the trigger is a runtime-data change (e.g. slides added) rather than a
    prompt-configuration change.
    """
    try:
        org_uuid = UUID(str(organization_id))
    except (ValueError, TypeError):
        logger.warning("Cannot sync prompt snapshot for invalid organization_id=%s", organization_id)
        return False

    try:
        async with get_postgres_read_session() as session:
            sales_agent_repo = SalesAgentRepository(session)
            org_repo = OrganizationRepository(session)
            sales_agent = await sales_agent_repo.get_by_organization_id(org_uuid)
            if not sales_agent or not sales_agent.is_active:
                logger.info("No active sales agent for org %s; skipping prompt snapshot sync", org_uuid)
                return False
            organization = await org_repo.get_by_id(org_uuid)
            org_name = organization.name if organization and organization.name else None

        return await sync_sales_agent_prompt_snapshot(
            sales_agent=sales_agent,
            organization_name=org_name,
            langfuse_label=langfuse_label,
            include_runtime_presentation_section=True,
            include_runtime_documentation_catalog=True,
            include_runtime_segment_catalog=True,
            runtime_sections_only=runtime_sections_only,
        )
    except Exception as e:
        logger.warning(
            "Failed to sync prompt snapshot for org %s: %s",
            org_uuid,
            describe_exception(e),
            exc_info=True,
        )
        return False


def build_prompt_from_langfuse_or_local(
    sales_agent: Optional[SalesAgent],
    organization_name: Optional[str] = None,
    use_langfuse: bool = True,
    langfuse_label: str = "production",
    prefer_org_prompt: bool = True,
    allow_generic_langfuse_prompt: bool = True,
) -> tuple[str, Optional[object]]:
    """
    Build complete system prompt, trying Langfuse first with local fallback.

    This function attempts to fetch the compiled prompt from Langfuse first.
    If Langfuse is unavailable or the prompt doesn't exist, it falls back to
    building the prompt locally using the block-based local assembly.

    Args:
        sales_agent: Sales agent configuration (if available)
        organization_name: Organization name for personalization
        use_langfuse: Whether to try Langfuse first (default True)
        langfuse_label: Langfuse prompt label to use (default "production")
        prefer_org_prompt: Prefer org-scoped prompt snapshot when available
        allow_generic_langfuse_prompt: If False, org-backed runtimes will refuse the
            generic block-composed fallback and fall back to local assembly
            when an org snapshot is unavailable.

    Returns:
        Tuple of (prompt_text, langfuse_prompt_object)
        The langfuse_prompt_object is None if using local fallback
    """
    config = build_prompt_config(sales_agent, organization_name)

    if use_langfuse and is_langfuse_available():
        try:
            prompt_variables = _build_langfuse_prompt_variables(config, section_overrides={})

            org_prompt_text = None
            prompt_obj = None
            if prefer_org_prompt and sales_agent and getattr(sales_agent, "organization_id", None):
                org_prompt_text, prompt_obj = get_compiled_org_sales_agent_prompt(
                    str(sales_agent.organization_id),
                    agent_name=config.agent_name,
                    company_name=config.company_name,
                    contact_email=config.contact_email,
                    prompt_variables=prompt_variables,
                    label=langfuse_label,
                )

            if org_prompt_text:
                compiled = _apply_prompt_capability_constraints(org_prompt_text, sales_agent)
                prompt_name = getattr(prompt_obj, "name", "") if prompt_obj else ""
                logger.info(
                    f"Using org-specific Langfuse prompt '{prompt_name}' "
                    f"(label={langfuse_label}, agent={config.agent_name})"
                )
                return compiled, prompt_obj

            if (
                not allow_generic_langfuse_prompt
                and prefer_org_prompt
                and bool(sales_agent and getattr(sales_agent, "organization_id", None))
            ):
                logger.warning(
                    "Org-specific Langfuse snapshot missing for org %s; refusing generic Langfuse prompt and falling back to local prompt assembly",
                    getattr(sales_agent, "organization_id", None),
                )
            else:
                return _build_block_based_prompt(
                    sales_agent,
                    config,
                    langfuse_label=langfuse_label,
                    use_langfuse=True,
                )

        except Exception as e:
            logger.warning(f"Failed to get Langfuse prompt, falling back to local: {e}")

    logger.info("Using local block-based prompt building (Langfuse unavailable or prompt not found)")
    return _build_local_block_prompt(sales_agent, config), None

def get_content_strategy_note(sales_agent: Optional[SalesAgent]) -> str:
    """
    Get a note about content strategy based on sales agent configuration.

    Args:
        sales_agent: Sales agent configuration

    Returns:
        Content strategy note for system instruction
    """
    if not sales_agent:
        return ""

    strategy_parts = []

    if sales_agent.use_active_deck:
        strategy_parts.append("the organization's active presentation deck")

    if sales_agent.use_all_videos:
        strategy_parts.append("all organization videos")

    if not strategy_parts:
        return ""

    resources = " and ".join(strategy_parts)

    return (
        f"\n\n## CONTENT RESOURCES:"
        f"\nYou have access to {resources}. "
        "Use these resources proactively to demonstrate features and answer questions visually."
    )


def build_visitor_company_section(context: Optional[VisitorCompanyContext]) -> str:
    """
    Build rich context section for visitor's company.

    Provides detailed facts that the system prompt uses to craft
    thoughtful opener questions and personalize the conversation.

    Args:
        context: VisitorCompanyContext with company research results

    Returns:
        Formatted context section string, or empty string if no context
    """
    if not context or not context.research_successful:
        return ""

    lines = [
        "## VISITOR'S COMPANY",
        f"- **Company:** {context.company_name}",
        f"- **What they do:** {context.what_they_do}",
        f"- **Who they sell to:** {context.who_they_sell_to}",
    ]

    if context.primary_users and context.primary_users != "Not specified":
        lines.append(f"- **Primary users:** {context.primary_users}")

    if context.product_type and context.product_type != "Not specified":
        lines.append(f"- **Product type:** {context.product_type}")

    return "\n".join(lines)
