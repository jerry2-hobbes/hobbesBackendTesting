#!/usr/bin/env python3
"""
Backfill organization-specific Langfuse prompt snapshots from SalesAgent configs.

Usage examples:
    python scripts/backfill_org_langfuse_prompts.py --dry-run
    python scripts/backfill_org_langfuse_prompts.py --limit 25
    python scripts/backfill_org_langfuse_prompts.py --org-id <org_uuid>
    python scripts/backfill_org_langfuse_prompts.py --label production
    python scripts/backfill_org_langfuse_prompts.py --sync-base-sections --verify-base-sections

Environment variables required:
    LANGFUSE_SECRET_KEY
    LANGFUSE_PUBLIC_KEY
Optional:
    LANGFUSE_BASE_URL
    LANGFUSE_ENABLED
"""

import argparse
import asyncio
import logging
import os
import sys
from typing import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import joinedload

# Add backend to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.models.sales_agent import SalesAgent
from db.postgres.postgres_session import get_postgres_read_session
from common.error_utils import describe_exception
from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot
from services.langfuse_service import is_langfuse_available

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
            .options(joinedload(SalesAgent.organization), joinedload(SalesAgent.prompt_config))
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


async def _run_backfill(args: argparse.Namespace) -> int:
    if not is_langfuse_available():
        logger.error("Langfuse is not available. Check LANGFUSE credentials/config.")
        return 2

    if args.sync_base_sections or args.verify_base_sections:
        from scripts.sync_prompts_to_langfuse import (
            get_langfuse_client,
            sync_prompts,
            verify_prompts,
        )

        logger.info(
            "Base prompt sync requested: sync=%s verify=%s dry_run=%s",
            args.sync_base_sections,
            args.verify_base_sections,
            args.dry_run,
        )
        client = get_langfuse_client()
        try:
            if args.sync_base_sections:
                created, updated, skipped = sync_prompts(client, dry_run=args.dry_run)
                logger.info(
                    "Base prompt sync complete: created=%d updated=%d skipped=%d dry_run=%s",
                    created,
                    updated,
                    skipped,
                    args.dry_run,
                )
            if args.verify_base_sections:
                verified = verify_prompts(client)
                if not verified:
                    logger.error("Base prompt verification failed")
                    return 1
                logger.info("Base prompt verification passed")
        finally:
            try:
                client.flush()
            except Exception:
                pass

    if args.skip_org_backfill:
        logger.info("Skipping org snapshot backfill by request (--skip-org-backfill)")
        return 0

    agents = await _load_agents(
        org_ids=args.org_id,
        include_inactive=args.include_inactive,
        limit=args.limit,
    )

    if not agents:
        logger.info("No sales agents found for backfill.")
        return 0

    logger.info(
        "Backfill start: agents=%d dry_run=%s label=%s include_inactive=%s",
        len(agents),
        args.dry_run,
        args.label,
        args.include_inactive,
    )

    synced = 0
    failed = 0

    for idx, agent in enumerate(agents, start=1):
        org_id = str(agent.organization_id)
        org_name = agent.organization.name if getattr(agent, "organization", None) else None

        if args.dry_run:
            logger.info(
                "[%d/%d] DRY RUN would sync org=%s name=%s active=%s",
                idx,
                len(agents),
                org_id,
                org_name or "unknown",
                bool(agent.is_active),
            )
            synced += 1
            continue

        try:
            ok = await asyncio.wait_for(
                sync_sales_agent_prompt_snapshot(
                    sales_agent=agent,
                    organization_name=org_name,
                    langfuse_label=args.label,
                ),
                timeout=args.timeout_seconds,
            )
            if ok:
                synced += 1
                logger.info("[%d/%d] synced org=%s", idx, len(agents), org_id)
            else:
                failed += 1
                logger.warning("[%d/%d] failed org=%s (sync returned false)", idx, len(agents), org_id)
        except asyncio.TimeoutError:
            failed += 1
            logger.warning(
                "[%d/%d] failed org=%s error=TimeoutError: sync timed out after %.1fs",
                idx,
                len(agents),
                org_id,
                args.timeout_seconds,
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
        "Backfill complete: total=%d synced=%d failed=%d dry_run=%s",
        len(agents),
        synced,
        failed,
        args.dry_run,
    )
    return 1 if failed else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill org-specific Langfuse prompt snapshots")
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
        help="Langfuse label for snapshots (default: production).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=20.0,
        help="Per-org sync timeout in seconds (default: 20.0).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be synced without writing to Langfuse.",
    )
    parser.add_argument(
        "--sync-base-sections",
        action="store_true",
        help="Also sync canonical base section prompts to Langfuse before org backfill.",
    )
    parser.add_argument(
        "--verify-base-sections",
        action="store_true",
        help="Verify canonical base section prompts in Langfuse before org backfill.",
    )
    parser.add_argument(
        "--skip-org-backfill",
        action="store_true",
        help="Only run base section sync/verify steps and skip org snapshot backfill.",
    )
    return parser


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    args = _build_parser().parse_args()
    return asyncio.run(_run_backfill(args))


if __name__ == "__main__":
    raise SystemExit(main())
