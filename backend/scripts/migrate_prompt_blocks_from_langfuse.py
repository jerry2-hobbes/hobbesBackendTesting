#!/usr/bin/env python3
"""
Migrate org prompt storage from compiled Langfuse prompts into block fields.

Default mode is conservative:
- source of truth must be an org-specific Langfuse prompt snapshot
- runtime-appended asset sections are stripped before extraction
- extracted blocks are written to sales_agent_prompt_configs

Optional global fallback is available, but disabled by default because it may
rely on stale DB-derived org variables.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import joinedload

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.models.sales_agent import SalesAgent
from db.postgres.postgres_session import get_postgres_read_session, get_postgres_session
from db.repositories.sales_agent_repository import SalesAgentRepository
from common.error_utils import describe_exception
from prompt_optimizer.services.prompt_service import PromptService
from services.langfuse_service import (
    get_individual_prompt,
    get_sales_agent_full_prompt,
    is_langfuse_available,
)
from voice_pipeline.services.sales_agent import (
    build_prompt_block_migration_metadata,
    extract_prompt_blocks_from_compiled_prompt,
)
from voice_pipeline.services.sales_agent.prompt_block_migration import (
    llm_assist_prompt_block_extraction,
    rebuild_prompt_from_migrated_blocks,
)
from voice_pipeline.services.sales_agent_service import build_prompt_config

logger = logging.getLogger(__name__)


def _parse_org_ids(raw_ids: Sequence[str]) -> list[UUID]:
    parsed: list[UUID] = []
    for raw in raw_ids:
        try:
            parsed.append(UUID(str(raw)))
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid org id '{raw}': {e}") from e
    return parsed


async def _load_agents(
    org_ids: Sequence[str],
    include_inactive: bool,
    limit: int | None,
) -> list[SalesAgent]:
    parsed_org_ids = _parse_org_ids(org_ids)

    async with get_postgres_read_session() as session:
        stmt = (
            select(SalesAgent)
            .options(
                joinedload(SalesAgent.organization),
                joinedload(SalesAgent.prompt_config),
            )
            .order_by(SalesAgent.updated_at.desc())
        )

        if parsed_org_ids:
            stmt = stmt.where(SalesAgent.organization_id.in_(parsed_org_ids))
        if not include_inactive:
            stmt = stmt.where(SalesAgent.is_active.is_(True))
        if limit and limit > 0:
            stmt = stmt.limit(limit)

        result = await session.execute(stmt)
        return list(result.scalars().all())


def _normalize_for_compare(text: str) -> str:
    import re

    text = (text or "").replace("\r\n", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _fetch_langfuse_org_prompt(
    *,
    org_id: str,
    label: str,
) -> tuple[Optional[str], Optional[object], Optional[str], str]:
    prompt_service = PromptService()
    prompt_name = prompt_service.find_org_prompt_name(org_id)
    if not prompt_name:
        return None, None, None, "missing_org_snapshot"

    prompt_text, prompt_obj = prompt_service.get_prompt_from_langfuse(prompt_name, label=label, cache_ttl_seconds=0)
    if not prompt_text:
        return None, None, prompt_name, "missing_prompt_text"

    return prompt_text, prompt_obj, prompt_name, "org_snapshot"


def _fetch_langfuse_global_prompt_for_agent(
    *,
    sales_agent: SalesAgent,
    organization_name: Optional[str],
    label: str,
) -> tuple[Optional[str], Optional[object], str]:
    config = build_prompt_config(sales_agent, organization_name)
    compiled, prompt_obj = get_sales_agent_full_prompt(
        agent_name=config.agent_name,
        company_name=config.company_name,
        contact_email=config.contact_email,
        organization_id=None,
        prompt_variables=None,
        section_overrides=None,
        prefer_org_prompt=False,
        label=label,
        fallback_to_local=False,
    )
    return compiled, prompt_obj, "global_fallback"


async def _write_migrated_blocks(
    *,
    sales_agent_id: UUID,
    company_prompt_body: str,
    tools_policy_prompt: str,
    metadata: dict,
) -> None:
    async with get_postgres_session() as session:
        repo = SalesAgentRepository(session)
        agent = await repo.update_agent(
            sales_agent_id,
            company_prompt_body=company_prompt_body,
            tools_policy_prompt=tools_policy_prompt,
            prompt_block_migration_metadata=metadata,
        )
        if agent is None:
            raise ValueError(f"Sales agent {sales_agent_id} not found during write")
        await session.commit()


async def _run_migration(args: argparse.Namespace) -> int:
    if not is_langfuse_available():
        logger.error("Langfuse is not available. Check LANGFUSE credentials/config.")
        return 2

    agents = await _load_agents(
        org_ids=args.org_id,
        include_inactive=args.include_inactive,
        limit=args.limit,
    )
    if not agents:
        logger.info("No sales agents found for migration.")
        return 0

    hobbes_prompt = ""
    tools_prompt = ""
    api_key = None
    if args.validate:
        hobbes_prompt, _ = get_individual_prompt(
            "get_hobbes_proprietary_section",
            label=args.label,
        )
        if not hobbes_prompt:
            logger.error("Missing canonical Langfuse prompt 'get_hobbes_proprietary_section'")
            return 2
    if args.llm_assist:
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            logger.error("Missing GEMINI_API_KEY / GOOGLE_API_KEY for --llm-assist")
            return 2
        if not hobbes_prompt:
            hobbes_prompt, _ = get_individual_prompt(
                "get_hobbes_proprietary_section",
                label=args.label,
            )
        tools_prompt, _ = get_individual_prompt(
            "get_tools_action_policy_section",
            label=args.label,
        )
        if not hobbes_prompt:
            logger.error("Missing canonical Langfuse prompt 'get_hobbes_proprietary_section'")
            return 2
        if not tools_prompt:
            logger.error("Missing canonical Langfuse prompt 'get_tools_action_policy_section'")
            return 2

    logger.info(
        "Prompt block migration start: agents=%d dry_run=%s label=%s allow_global_fallback=%s validate=%s llm_assist=%s",
        len(agents),
        args.dry_run,
        args.label,
        args.allow_global_fallback,
        args.validate,
        args.llm_assist,
    )

    migrated = 0
    skipped = 0
    failed = 0

    for idx, agent in enumerate(agents, start=1):
        org_id = str(agent.organization_id)
        org_name = agent.organization.name if getattr(agent, "organization", None) else None

        try:
            prompt_text, prompt_obj, prompt_name, source_kind = _fetch_langfuse_org_prompt(
                org_id=org_id,
                label=args.label,
            )

            if not prompt_text and args.allow_global_fallback:
                prompt_text, prompt_obj, source_kind = _fetch_langfuse_global_prompt_for_agent(
                    sales_agent=agent,
                    organization_name=org_name,
                    label=args.label,
                )
                prompt_name = getattr(prompt_obj, "name", None) if prompt_obj else "sales_agent_full"

            if not prompt_text:
                skipped += 1
                logger.warning(
                    "[%d/%d] skipped org=%s reason=%s",
                    idx,
                    len(agents),
                    org_id,
                    source_kind,
                )
                continue

            extracted = extract_prompt_blocks_from_compiled_prompt(prompt_text)
            company_prompt_body = extracted["company_prompt_body"]
            tools_policy_prompt = extracted["tools_policy_prompt"]
            llm_synthesis_summary = None
            llm_review_notes = None

            if args.llm_assist:
                llm_draft = llm_assist_prompt_block_extraction(
                    base_prompt=extracted["base_prompt"],
                    deterministic_company_prompt_body=company_prompt_body,
                    deterministic_tools_policy_prompt=tools_policy_prompt,
                    hobbes_proprietary_section=hobbes_prompt,
                    canonical_tools_policy_section=tools_prompt,
                    include_video_tools=bool(getattr(agent, "use_all_videos", True)),
                    include_slides=bool(getattr(agent, "use_active_deck", True)),
                    include_documentation=bool(getattr(agent, "use_documentation", False)),
                    model=args.model,
                    api_key=api_key,
                )
                company_prompt_body = llm_draft.company_prompt_body
                tools_policy_prompt = llm_draft.tools_policy_prompt
                llm_synthesis_summary = llm_draft.synthesis_summary
                llm_review_notes = list(llm_draft.review_notes or [])

            validation_passed = None
            if args.validate:
                rebuilt_prompt = rebuild_prompt_from_migrated_blocks(
                    hobbes_prompt,
                    company_prompt_body,
                    tools_policy_prompt,
                )
                validation_passed = (
                    _normalize_for_compare(extracted["base_prompt"]) == _normalize_for_compare(rebuilt_prompt)
                )

            metadata = build_prompt_block_migration_metadata(
                source_prompt_name=prompt_name or "unknown",
                source_prompt_version=getattr(prompt_obj, "version", None) if prompt_obj else None,
                source_label=args.label,
                source_kind=source_kind,
                company_prompt_body=company_prompt_body,
                tools_policy_prompt=tools_policy_prompt,
                validation_passed=validation_passed,
                llm_assist_used=bool(args.llm_assist),
                llm_model=args.model if args.llm_assist else None,
                llm_synthesis_summary=llm_synthesis_summary,
                llm_review_notes=llm_review_notes,
            )

            if args.dry_run:
                migrated += 1
                logger.info(
                    "[%d/%d] DRY RUN would migrate org=%s source=%s prompt=%s company_chars=%d tools_chars=%d validation=%s llm_assist=%s",
                    idx,
                    len(agents),
                    org_id,
                    source_kind,
                    prompt_name,
                    len(company_prompt_body),
                    len(tools_policy_prompt),
                    validation_passed,
                    args.llm_assist,
                )
                if args.llm_assist and llm_synthesis_summary:
                    logger.info(
                        "[%d/%d] LLM summary for org=%s: %s",
                        idx,
                        len(agents),
                        org_id,
                        llm_synthesis_summary,
                    )
                continue

            await _write_migrated_blocks(
                sales_agent_id=agent.id,
                company_prompt_body=company_prompt_body,
                tools_policy_prompt=tools_policy_prompt,
                metadata=metadata,
            )
            migrated += 1
            logger.info(
                "[%d/%d] migrated org=%s source=%s prompt=%s version=%s validation=%s llm_assist=%s",
                idx,
                len(agents),
                org_id,
                source_kind,
                prompt_name,
                getattr(prompt_obj, "version", None) if prompt_obj else None,
                validation_passed,
                args.llm_assist,
            )
        except Exception as e:
            failed += 1
            logger.warning(
                "[%d/%d] failed org=%s error=%s",
                idx,
                len(agents),
                org_id,
                describe_exception(e),
            )

    logger.info(
        "Prompt block migration complete: total=%d migrated=%d skipped=%d failed=%d dry_run=%s",
        len(agents),
        migrated,
        skipped,
        failed,
        args.dry_run,
    )
    return 1 if failed else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Migrate sales-agent prompt blocks from Langfuse")
    parser.add_argument(
        "--org-id",
        action="append",
        default=[],
        help="Optional org UUID filter (can be passed multiple times).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of agents to process.",
    )
    parser.add_argument(
        "--include-inactive",
        action="store_true",
        help="Include inactive sales agents (default: active only).",
    )
    parser.add_argument(
        "--label",
        type=str,
        default="production",
        help="Langfuse label to read from (default: production).",
    )
    parser.add_argument(
        "--allow-global-fallback",
        action="store_true",
        help="If an org snapshot is missing, allow fallback to the generic Langfuse prompt compilation.",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Rebuild prompt from migrated blocks and record whether it matches the source prompt after normalization.",
    )
    parser.add_argument(
        "--llm-assist",
        action="store_true",
        help="Use Gemini to clean up deterministic extraction into the new block format.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default="gemini-3.1-pro-preview",
        help="Gemini model to use with --llm-assist.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be migrated without writing to Postgres.",
    )
    return parser


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    args = _build_parser().parse_args()
    return asyncio.run(_run_migration(args))


if __name__ == "__main__":
    raise SystemExit(main())
