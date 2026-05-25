"""
Shared concurrency-guard utility.

Provides a generic ``check_and_clean_in_flight`` helper that encapsulates the
pattern used across batch scoring, optimization workflows, and knowledge-gap
analysis:

    1. Query for non-terminal ("in-flight") rows for an organization.
    2. Classify each row as **fresh** (still active) or **stale** (crashed).
    3. Mark stale rows as failed so the caller can proceed.
    4. Raise ``ConcurrencyConflictError`` if any fresh row exists.

Each call-site parameterises the query, time-reference extraction, and
stale-marking logic via small callbacks so the utility stays model-agnostic.
"""

from __future__ import annotations

import logging
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class ConcurrencyConflictError(Exception):
    """Raised when a run / batch is already in progress for an org."""


async def acquire_org_advisory_lock(
    session: AsyncSession,
    namespace: str,
    org_id: str,
) -> None:
    """Acquire a transaction-scoped PostgreSQL advisory lock for *namespace:org_id*.

    Uses ``pg_advisory_xact_lock`` so the lock is automatically released when
    the current transaction commits or rolls back.  The lock key is a
    deterministic CRC-32 derived from the namespace and org_id so it is stable
    across Python processes (unlike ``hash()`` which is randomised).
    """
    lock_key = zlib.crc32(f"{namespace}:{org_id}".encode()) & 0x7FFFFFFF
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


async def check_and_clean_in_flight(
    *,
    in_flight: Sequence[Any],
    stale_cutoff: datetime,
    get_reference_time: Callable[[Any], datetime | None],
    mark_stale: Callable[[Any], None],
    build_conflict_message: Callable[[Any], str],
    session: AsyncSession,
    exclude_id: str | None = None,
    get_id: Callable[[Any], str] = lambda r: str(r.id),
) -> None:
    """Check a list of in-flight rows and enforce one-at-a-time semantics.

    Parameters
    ----------
    in_flight:
        Already-fetched rows that represent active/non-terminal work items.
    stale_cutoff:
        Rows whose reference time is older than this are considered stale.
    get_reference_time:
        Extract the relevant timestamp from a row (e.g. ``started_at``).
    mark_stale:
        Mutate a stale row to mark it as failed (set status, error, etc.).
    build_conflict_message:
        Build the error message for ``ConcurrencyConflictError`` from a fresh row.
    session:
        SQLAlchemy async session — used to flush stale-mark changes.
    exclude_id:
        Optional row ID to skip (the caller's own row).
    get_id:
        Extract the string ID from a row (defaults to ``str(r.id)``).
    """
    stale_cleaned = False
    conflict_message: str | None = None

    for row in in_flight:
        if exclude_id and get_id(row) == exclude_id:
            continue

        ref_time = get_reference_time(row)
        if ref_time is not None and ref_time.tzinfo is None:
            ref_time = ref_time.replace(tzinfo=timezone.utc)

        is_fresh = ref_time is not None and ref_time > stale_cutoff

        if is_fresh:
            conflict_message = conflict_message or build_conflict_message(row)
            continue

        mark_stale(row)
        stale_cleaned = True

    if stale_cleaned:
        await session.flush()

    if conflict_message:
        raise ConcurrencyConflictError(conflict_message)
