#!/usr/bin/env python3
"""
Backfill resolution_type + resolution_type_confidence on existing
KnowledgeGapSummary rows (those where resolution_type IS NULL) using the same
Claude model Agent 3 uses during consolidation.

Idempotent: only touches NULL rows, safe to re-run.

Usage examples:
    python backend/scripts/backfill_kg_resolution_type.py --dry-run
    python backend/scripts/backfill_kg_resolution_type.py --org-id <org_uuid>
    python backend/scripts/backfill_kg_resolution_type.py  # iterates all orgs
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel as PydanticBase, Field
from sqlalchemy import select

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.models.knowledge_gap import KnowledgeGapSummary
from db.postgres.postgres_session import get_postgres_session
from evals.knowledge_gap_service import KnowledgeGapService, _CONSOLIDATION_MODEL, _API_TIMEOUT

logger = logging.getLogger(__name__)


_RESOLUTION_TYPES = Literal["prompt_update", "other"]


class _ResolutionClassification(PydanticBase):
    """LLM output schema for single-summary classification."""

    resolution_type: _RESOLUTION_TYPES
    resolution_type_confidence: float = Field(ge=0.0, le=1.0)


# Sentinel returned by _call_structured_claude when parsing fails after retries.
# `_classify_summary` detects this exact instance and treats it as a failure
# rather than a real classification. confidence=0.0 means "do not persist".
_CLASSIFICATION_PARSE_FAILURE = _ResolutionClassification(
    resolution_type="other",
    resolution_type_confidence=0.0,
)


def _build_classification_prompt(
    *, topic: str, category: str, summary: str, suggested_action: Optional[str]
) -> str:
    return f"""You are classifying a knowledge gap summary by where its fix lives.

<summary>
  <topic>{topic}</topic>
  <category>{category}</category>
  <body>{summary}</body>
  <suggested_action>{suggested_action or ""}</suggested_action>
</summary>

<instructions>
resolution_type field: must be exactly one of — prompt_update | other

- prompt_update: the fix requires editing the system prompt / agent
  instructions. Examples: agent's tone, answer style, targeting logic,
  how it handles specific scenarios, what it refuses to do, its fallback
  behavior when it lacks information.
- other: any other fix — missing knowledge base content, outdated demo
  recordings, incorrect agent configuration, or ambiguous cases.

If the gap could be addressed in multiple ways, choose prompt_update ONLY
if changing the prompt would meaningfully reduce the gap on its own.
Otherwise use other.

resolution_type_confidence field: float 0.0–1.0. Use < 0.6 when the gap
straddles the two.
</instructions>
"""


async def _classify_summary(
    service: KnowledgeGapService, summary: KnowledgeGapSummary
) -> Optional[_ResolutionClassification]:
    model = os.getenv("KNOWLEDGE_GAP_CONSOLIDATION_MODEL", _CONSOLIDATION_MODEL)
    prompt = _build_classification_prompt(
        topic=summary.topic or "",
        category=summary.category or "",
        summary=summary.summary or "",
        suggested_action=summary.suggested_action,
    )
    try:
        result = await service._call_structured_claude(
            prompt=prompt,
            model=model,
            schema_model=_ResolutionClassification,
            max_output_tokens=256,
            log_label="KG resolution-type backfill",
            empty_response=_CLASSIFICATION_PARSE_FAILURE,
            timeout_seconds=_API_TIMEOUT,
        )
    except Exception as exc:
        logger.warning(
            "Classification failed for summary %s (topic=%r): %s",
            summary.id,
            summary.topic,
            exc,
        )
        return None
    # Distinguish a real classification from the parse-failure sentinel; the
    # latter must NOT be persisted (confidence=0.0 is its only marker).
    if result is _CLASSIFICATION_PARSE_FAILURE:
        return None
    return result


async def _backfill_for_org(
    *, organization_id: str, dry_run: bool
) -> tuple[int, int, int]:
    """Returns (processed, skipped, failed) for one org."""
    processed = 0
    skipped = 0
    failed = 0

    async with get_postgres_session() as session:
        result = await session.execute(
            select(KnowledgeGapSummary).where(
                KnowledgeGapSummary.organization_id == organization_id,
                KnowledgeGapSummary.resolution_type.is_(None),
            )
        )
        rows = list(result.scalars().all())
        if not rows:
            logger.info("org=%s: nothing to backfill", organization_id)
            return 0, 0, 0

        service = KnowledgeGapService(session)
        for row in rows:
            classification = await _classify_summary(service, row)
            if classification is None:
                failed += 1
                continue

            if dry_run:
                logger.info(
                    "DRY-RUN org=%s summary=%s topic=%r -> %s (confidence=%.2f)",
                    organization_id,
                    row.id,
                    row.topic,
                    classification.resolution_type,
                    classification.resolution_type_confidence,
                )
                skipped += 1
                continue

            row.resolution_type = classification.resolution_type
            row.resolution_type_confidence = classification.resolution_type_confidence
            processed += 1

        if not dry_run:
            await session.commit()

        logger.info(
            "org=%s: processed=%d skipped=%d failed=%d (candidates=%d)",
            organization_id,
            processed,
            skipped,
            failed,
            len(rows),
        )
        return processed, skipped, failed


async def _list_orgs_with_candidates() -> list[str]:
    async with get_postgres_session() as session:
        result = await session.execute(
            select(KnowledgeGapSummary.organization_id)
            .where(KnowledgeGapSummary.resolution_type.is_(None))
            .distinct()
        )
        return [str(row[0]) for row in result.all()]


async def _run(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.org_id:
        try:
            UUID(args.org_id)
        except ValueError:
            logger.error("--org-id must be a valid UUID; got %r", args.org_id)
            return 2
        org_ids = [args.org_id]
    else:
        org_ids = await _list_orgs_with_candidates()
        if not org_ids:
            logger.info("Backfill complete: processed=0 skipped=0 failed=0 dry_run=%s", args.dry_run)
            return 0

    total_processed = 0
    total_skipped = 0
    total_failed = 0
    for org_id in org_ids:
        processed, skipped, failed = await _backfill_for_org(
            organization_id=org_id, dry_run=args.dry_run
        )
        total_processed += processed
        total_skipped += skipped
        total_failed += failed

    logger.info(
        "Backfill complete: processed=%d skipped=%d failed=%d dry_run=%s",
        total_processed,
        total_skipped,
        total_failed,
        args.dry_run,
    )
    return 1 if total_failed else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Backfill KnowledgeGapSummary.resolution_type for NULL rows"
    )
    parser.add_argument(
        "--org-id",
        type=str,
        default=None,
        help="Scope to a single organization UUID. Omit to iterate all orgs with candidates.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log what would be classified without persisting changes.",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run(_build_parser().parse_args())))
