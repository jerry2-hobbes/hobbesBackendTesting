#!/usr/bin/env python3
"""
Backfill canonical prompt version metadata for historical org-scoped Langfuse prompt versions.

Usage examples:
    python backend/scripts/backfill_prompt_version_metadata.py --dry-run
    python backend/scripts/backfill_prompt_version_metadata.py --org-id <org_uuid>
    python backend/scripts/backfill_prompt_version_metadata.py --prompt-name demo_agent_full_acme_org_x
    python backend/scripts/backfill_prompt_version_metadata.py --limit 25 --force
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.models.prompt_version_metadata import PromptVersionMetadata
from db.postgres.postgres_session import get_postgres_read_session
from services.langfuse_service import get_langfuse, is_org_sales_agent_prompt_name
from services.prompt_version_metadata_service import (
    PromptVersionMetadataService,
    build_compact_prompt_diff,
)

logger = logging.getLogger(__name__)

_ORG_SUFFIX_RE = re.compile(r"_org_([0-9a-f_]+)$", re.IGNORECASE)


def _extract_org_id_from_prompt_name(prompt_name: str) -> Optional[str]:
    match = _ORG_SUFFIX_RE.search(prompt_name or "")
    if not match:
        return None
    normalized = match.group(1).replace("_", "-")
    try:
        return str(UUID(normalized))
    except ValueError:
        return None


async def _list_org_prompts(
    *,
    org_ids: set[str],
    prompt_names: set[str],
    limit: Optional[int],
) -> list[tuple[str, list[int]]]:
    client = get_langfuse()
    if client is None:
        raise RuntimeError("Langfuse client not available")

    page = 1
    page_size = 100
    found: list[tuple[str, list[int]]] = []
    while True:
        response = await asyncio.to_thread(client.api.prompts.list, limit=page_size, page=page)
        items = response.data or []
        for item in items:
            prompt_name = getattr(item, "name", "") or ""
            if not is_org_sales_agent_prompt_name(prompt_name):
                continue
            if prompt_names and prompt_name not in prompt_names:
                continue
            org_id = _extract_org_id_from_prompt_name(prompt_name)
            if org_ids and org_id not in org_ids:
                continue
            versions = sorted(getattr(item, "versions", []) or [])
            found.append((prompt_name, versions))
            if limit and len(found) >= limit:
                return found[:limit]
        if len(items) < page_size:
            break
        page += 1
    return found


async def _load_existing_versions(
    *,
    organization_id: str,
    prompt_name: str,
) -> set[int]:
    org_uuid = UUID(organization_id)
    async with get_postgres_read_session() as session:
        result = await session.execute(
            select(PromptVersionMetadata.version).where(
                PromptVersionMetadata.organization_id == org_uuid,
                PromptVersionMetadata.prompt_name == prompt_name,
            )
        )
        return {int(version) for version in result.scalars().all()}


async def _load_optimizer_run(
    *,
    organization_id: str,
    prompt_name: str,
    version: int,
) -> Optional[dict[str, Any]]:
    query = text(
        """
        SELECT *
        FROM prompt_optimization_runs
        WHERE organization_id = :organization_id
          AND prompt_name = :prompt_name
          AND new_prompt_version = :version
        ORDER BY created_at DESC
        LIMIT 1
        """
    )
    async with get_postgres_read_session() as session:
        result = await session.execute(
            query,
            {
                "organization_id": organization_id,
                "prompt_name": prompt_name,
                "version": str(version),
            },
        )
        row = result.mappings().first()
        return dict(row) if row else None


async def _fetch_prompt_text(
    *,
    prompt_name: str,
    version: int,
) -> str:
    client = get_langfuse()
    if client is None:
        return ""
    detail = await asyncio.to_thread(
        client.api.prompts.get,
        prompt_name=prompt_name,
        version=version,
    )
    return str(getattr(detail, "prompt", "") or "")


async def _backfill_prompt(
    *,
    metadata_service: PromptVersionMetadataService,
    prompt_name: str,
    versions: list[int],
    dry_run: bool,
    force: bool,
) -> tuple[int, int, int]:
    organization_id = _extract_org_id_from_prompt_name(prompt_name)
    if not organization_id:
        logger.warning("Skipping prompt with unparseable org id: %s", prompt_name)
        return 0, 1, 0

    existing_versions = set()
    if not force:
        existing_versions = await _load_existing_versions(
            organization_id=organization_id,
            prompt_name=prompt_name,
        )

    processed = 0
    skipped = 0
    failed = 0
    prompt_text_cache: dict[int, str] = {}
    for index, version in enumerate(versions):
        if version in existing_versions:
            skipped += 1
            continue

        try:
            current_text = prompt_text_cache.get(version)
            if current_text is None:
                current_text = await _fetch_prompt_text(prompt_name=prompt_name, version=version)
                prompt_text_cache[version] = current_text

            previous_text = ""
            if index > 0:
                previous_version = versions[index - 1]
                previous_text = prompt_text_cache.get(previous_version)
                if previous_text is None:
                    previous_text = await _fetch_prompt_text(
                        prompt_name=prompt_name,
                        version=previous_version,
                    )
                    prompt_text_cache[previous_version] = previous_text

            run_row = await _load_optimizer_run(
                organization_id=organization_id,
                prompt_name=prompt_name,
                version=version,
            )
            run_config = run_row.get("config") if run_row else {}
            if not isinstance(run_config, dict):
                run_config = {}

            context = {
                "source_type": "optimizer_auto" if run_row else "db_snapshot",
                "prompt_name": prompt_name,
                "improvement_request": run_config.get("improvement_request"),
                "improvement_focus_summary": run_config.get("improvement_focus_summary"),
                "changes_summary": (run_row or {}).get("changes_summary"),
                "diff_summary": (run_row or {}).get("prompt_diff")
                or build_compact_prompt_diff(previous_text, current_text),
                "original_prompt": previous_text,
                "updated_prompt": current_text,
            }
            created_by_user_id = (run_row or {}).get("created_by_user_id")
            optimization_run_id = str((run_row or {}).get("id")) if (run_row or {}).get("id") else None

            if dry_run:
                preview = await metadata_service.prepare_metadata_payload(
                    organization_id=organization_id,
                    prompt_name=prompt_name,
                    version=version,
                    created_by_user_id=str(created_by_user_id) if created_by_user_id else None,
                    source_type=context["source_type"],
                    optimization_run_id=optimization_run_id,
                    context=context,
                )
                logger.info(
                    "DRY RUN prompt=%s version=%s source=%s created_by=%s summary=%s",
                    prompt_name,
                    version,
                    preview["source_type"],
                    preview["created_by"],
                    preview["summary"],
                )
                processed += 1
                continue

            await metadata_service.upsert_metadata(
                organization_id=organization_id,
                prompt_name=prompt_name,
                version=version,
                created_by_user_id=str(created_by_user_id) if created_by_user_id else None,
                source_type=context["source_type"],
                optimization_run_id=optimization_run_id,
                context=context,
            )
            processed += 1
        except Exception as exc:
            failed += 1
            logger.exception(
                "Failed to backfill prompt=%s version=%s: %s",
                prompt_name,
                version,
                exc,
            )

    return processed, skipped, failed


async def _run(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    metadata_service = PromptVersionMetadataService()
    prompts = await _list_org_prompts(
        org_ids={str(UUID(org_id)) for org_id in args.org_id},
        prompt_names=set(args.prompt_name),
        limit=args.limit,
    )
    if not prompts:
        logger.info("No matching org prompts found.")
        return 0

    total_processed = 0
    total_skipped = 0
    total_failed = 0
    for prompt_name, versions in prompts:
        processed, skipped, failed = await _backfill_prompt(
            metadata_service=metadata_service,
            prompt_name=prompt_name,
            versions=versions,
            dry_run=args.dry_run,
            force=args.force,
        )
        total_processed += processed
        total_skipped += skipped
        total_failed += failed

    logger.info(
        "Backfill complete: prompts=%d processed=%d skipped=%d failed=%d dry_run=%s force=%s",
        len(prompts),
        total_processed,
        total_skipped,
        total_failed,
        args.dry_run,
        args.force,
    )
    return 1 if total_failed else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill prompt version metadata from Langfuse history")
    parser.add_argument(
        "--org-id",
        action="append",
        default=[],
        help="Optional organization UUID filter. Can be passed multiple times.",
    )
    parser.add_argument(
        "--prompt-name",
        action="append",
        default=[],
        help="Optional exact Langfuse prompt-name filter. Can be passed multiple times.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional limit on number of prompt names to process.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log what would be written without persisting rows.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Recompute and upsert metadata even when a row already exists.",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run(_build_parser().parse_args())))
