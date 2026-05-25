"""
Shared helpers for syncing the org-specific Langfuse prompt snapshot.

Two public entry points are provided so callers can pick the right sync
shape for the trigger:

* :func:`sync_full_prompt_snapshot` rebuilds the full prompt snapshot from
  the current SalesAgent + prompt config, used when prompt-config fields
  change (e.g. flipping ``use_all_videos`` or ``use_active_deck``).
* :func:`sync_runtime_prompt_snapshot` rebuilds only the runtime-appended
  sections (presentation decks, video segments, documentation catalog)
  while preserving the rest of the snapshot. Used when only runtime
  catalog state changes (e.g. activating a deck that was already in the
  org).

Both load fresh state internally from ``organization_id`` — never accept a
transaction-bound ORM object across the commit boundary, which would risk
``DetachedInstanceError`` / expired-attribute issues.

Both are best-effort: failures are logged at WARNING and swallowed, mirroring
the existing convention in ``sales_agents/service.py`` and the in-router
``_sync_org_prompt_snapshot`` helpers.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional
from uuid import UUID

from common.error_utils import describe_exception
from voice_pipeline.services.sales_agent_service import (
    sync_sales_agent_prompt_snapshot_for_org_id,
)

logger = logging.getLogger(__name__)

# Initial timeout matches the existing presentation/documentation router
# helpers; the retry timeout is doubled to give a stuck transient call a
# second chance without blocking the caller indefinitely.
_PROMPT_SYNC_TIMEOUT_SECONDS = 15.0
_PROMPT_SYNC_RETRY_TIMEOUT_SECONDS = 30.0

_LOG_PREFIX = "[PROMPT_SNAPSHOT_SYNC]"


async def _sync_with_retry(
    organization_id: UUID,
    *,
    runtime_sections_only: bool,
) -> bool:
    """Wrap ``sync_sales_agent_prompt_snapshot_for_org_id`` with timeout + 1 retry.

    Returns ``True`` when the underlying call returned truthy within the
    timeout, ``False`` otherwise. All exceptions are caught and logged so
    callers can treat sync as advisory.
    """
    try:
        synced = await asyncio.wait_for(
            sync_sales_agent_prompt_snapshot_for_org_id(
                organization_id,
                runtime_sections_only=runtime_sections_only,
            ),
            timeout=_PROMPT_SYNC_TIMEOUT_SECONDS,
        )
        if not synced:
            logger.warning(
                "%s sync returned false for org %s (runtime_only=%s)",
                _LOG_PREFIX,
                organization_id,
                runtime_sections_only,
            )
        return bool(synced)
    except asyncio.TimeoutError:
        logger.warning(
            "%s sync timed out for org %s after %.1fs (runtime_only=%s); retrying once",
            _LOG_PREFIX,
            organization_id,
            _PROMPT_SYNC_TIMEOUT_SECONDS,
            runtime_sections_only,
        )
    except Exception as exc:
        logger.warning(
            "%s sync failed for org %s (runtime_only=%s): %s",
            _LOG_PREFIX,
            organization_id,
            runtime_sections_only,
            describe_exception(exc),
            exc_info=True,
        )
        return False

    # Retry path — only reached on initial timeout.
    try:
        synced = await asyncio.wait_for(
            sync_sales_agent_prompt_snapshot_for_org_id(
                organization_id,
                runtime_sections_only=runtime_sections_only,
            ),
            timeout=_PROMPT_SYNC_RETRY_TIMEOUT_SECONDS,
        )
        if not synced:
            logger.warning(
                "%s retry returned false for org %s (runtime_only=%s)",
                _LOG_PREFIX,
                organization_id,
                runtime_sections_only,
            )
        return bool(synced)
    except Exception as retry_error:
        logger.warning(
            "%s retry failed for org %s (runtime_only=%s): %s",
            _LOG_PREFIX,
            organization_id,
            runtime_sections_only,
            describe_exception(retry_error),
            exc_info=True,
        )
        return False


async def sync_full_prompt_snapshot(
    organization_id: UUID,
    user_id: Optional[UUID] = None,
) -> None:
    """Full prompt snapshot sync — used after prompt-config field changes.

    Equivalent in scope to the sales-agent update path
    (:meth:`SalesAgentService._sync_prompt_snapshot_best_effort`): rebuilds
    the entire prompt including capability text, business research, and
    runtime sections. Call after toggle flips (``use_all_videos``,
    ``use_active_deck``, ``use_documentation``) so the runtime picks up the
    new capability section text on the next conversation.

    ``user_id`` is currently unused by the underlying sync function — it is
    accepted here for interface symmetry with the future audit story; the
    parameter is logged but not propagated.
    """
    if user_id is not None:
        logger.debug(
            "%s full sync triggered by user %s for org %s",
            _LOG_PREFIX,
            user_id,
            organization_id,
        )
    await _sync_with_retry(organization_id, runtime_sections_only=False)


async def sync_runtime_prompt_snapshot(organization_id: UUID) -> None:
    """Runtime-only prompt snapshot sync — lighter path for catalog changes.

    Rebuilds only the runtime-appended sections (presentation decks, video
    segments, documentation catalog) while preserving every other prompt
    field on the existing snapshot. Use when the trigger is purely a
    runtime-data change (e.g. a deck became active) and the prompt-config
    fields themselves are unchanged.
    """
    await _sync_with_retry(organization_id, runtime_sections_only=True)
