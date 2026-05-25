#!/usr/bin/env python3
"""
Backfill the Accounts feature for existing data.

Four sequential phases, each idempotent and safely re-runnable:

  1. Populate `people_profiles.account_domain` for rows where it is NULL
     using `accounts.utils.extract_account_domain` (registrable domain via
     tldextract; free-provider rows leave it NULL by design).

  2. For each distinct (organization_id, account_domain) pair found in
     people_profiles, call `AccountRepository.upsert_after_session(...)`.
     Creates the account row (if missing) and recomputes its denormalized
     aggregates from the source-of-truth tables.

  3. Enrich pending accounts via Exa (synchronous within the script —
     the script is one-shot; no need for `asyncio.create_task`). Skipped
     when `--skip-enrichment` is set.

  4. Generate the per-person and per-account rolling summaries via Claude.
     Skipped when `--skip-summaries` is set.

Default behavior runs all four phases so the AccountsPage ships fully
populated on day one. Use `--dry-run` first to see what *would* happen.

Usage:
    python -m scripts.backfill_account_domain --dry-run
    python -m scripts.backfill_account_domain --no-dry-run
    python -m scripts.backfill_account_domain --no-dry-run --organization-id <uuid>
    python -m scripts.backfill_account_domain --no-dry-run --skip-summaries
    python -m scripts.backfill_account_domain --no-dry-run --limit 10 --verbose
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Optional

from sqlalchemy import and_, select

# Make the backend root importable when running as `python -m scripts.<name>`.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accounts.services.account_service import get_account_service  # noqa: E402
from accounts.utils import extract_account_domain  # noqa: E402
from db.models.account import Account  # noqa: E402
from db.models.people_profile import PeopleProfile  # noqa: E402
from db.postgres.postgres_session import get_postgres_session  # noqa: E402
from db.repositories.account_repository import AccountRepository  # noqa: E402

logger = logging.getLogger(__name__)


def _print_summary(stats: dict, dry_run: bool) -> None:
    print("\n" + "=" * 60)
    print(f"Accounts backfill summary (dry_run={dry_run})")
    for key in (
        "people_scanned",
        "people_updated",
        "people_skipped_already_set",
        "people_skipped_free_provider",
        "people_failed",
        "domain_pairs_found",
        "accounts_upserted",
        "accounts_failed",
        "enrichments_attempted",
        "enrichments_failed",
        "person_summaries_attempted",
        "person_summaries_failed",
        "account_summaries_attempted",
        "account_summaries_failed",
    ):
        print(f"  {key:<36} {stats.get(key, 0)}")
    print("=" * 60)


# ─── Phase 1: populate people_profiles.account_domain ─────────────────────────


async def phase_1_populate_account_domain(
    *,
    organization_id: Optional[str],
    limit: Optional[int],
    dry_run: bool,
    verbose: bool,
    stats: dict,
) -> None:
    logger.info("[Phase 1] Populating people_profiles.account_domain ...")

    async with get_postgres_session() as session:
        conditions = [PeopleProfile.account_domain.is_(None)]
        if organization_id:
            conditions.append(PeopleProfile.organization_id == organization_id)

        query = (
            select(PeopleProfile)
            .where(and_(*conditions))
            .order_by(PeopleProfile.created_at.asc())
        )
        if limit is not None:
            query = query.limit(limit)

        result = await session.execute(query)
        people = list(result.scalars().all())
        stats["people_scanned"] = len(people)

        for person in people:
            try:
                domain = extract_account_domain(person.email)
            except Exception as exc:
                logger.warning(
                    "extract_account_domain failed for %s: %s", person.email, exc
                )
                stats["people_failed"] += 1
                continue

            if domain is None:
                stats["people_skipped_free_provider"] += 1
                if verbose:
                    print(f"  [skip-free] {person.email}")
                continue

            if verbose:
                print(f"  [set] {person.email} -> {domain}")

            if dry_run:
                stats["people_updated"] += 1
                continue

            person.account_domain = domain
            stats["people_updated"] += 1

        if not dry_run and stats["people_updated"]:
            await session.commit()


# ─── Phase 2: create/recompute account rows ───────────────────────────────────


async def phase_2_upsert_accounts(
    *,
    organization_id: Optional[str],
    limit: Optional[int],
    dry_run: bool,
    verbose: bool,
    stats: dict,
) -> None:
    logger.info("[Phase 2] Creating / recomputing account rows ...")

    async with get_postgres_session() as session:
        repo = AccountRepository(session)
        pairs = await repo.list_distinct_org_domain_pairs(
            organization_id=organization_id,
            limit=limit,
        )
        stats["domain_pairs_found"] = len(pairs)

    for org_id, domain in pairs:
        if verbose:
            print(f"  [upsert] org={org_id} domain={domain}")

        if dry_run:
            stats["accounts_upserted"] += 1
            continue

        try:
            async with get_postgres_session() as session:
                repo = AccountRepository(session)
                await repo.upsert_after_session(org_id=org_id, account_domain=domain)
                await session.commit()
            stats["accounts_upserted"] += 1
        except Exception as exc:
            logger.error(
                "Phase 2 upsert failed for org=%s domain=%s: %s",
                org_id,
                domain,
                exc,
                exc_info=True,
            )
            stats["accounts_failed"] += 1


# ─── Phase 3: enrich pending accounts ─────────────────────────────────────────


async def _list_account_ids_for_enrichment(
    organization_id: Optional[str], limit: Optional[int]
) -> list[str]:
    async with get_postgres_session() as session:
        conditions = [Account.enrichment_status == "pending"]
        if organization_id:
            conditions.append(Account.organization_id == organization_id)

        query = select(Account.id).where(and_(*conditions))
        if limit is not None:
            query = query.limit(limit)
        result = await session.execute(query)
        return [str(row[0]) for row in result.all()]


async def phase_3_enrich(
    *,
    organization_id: Optional[str],
    limit: Optional[int],
    dry_run: bool,
    verbose: bool,
    stats: dict,
) -> None:
    logger.info("[Phase 3] Enriching pending accounts ...")
    ids = await _list_account_ids_for_enrichment(organization_id, limit)

    svc = get_account_service()
    for account_id in ids:
        if verbose:
            print(f"  [enrich] account_id={account_id}")
        if dry_run:
            stats["enrichments_attempted"] += 1
            continue
        try:
            await svc.enrich_account(account_id)
            stats["enrichments_attempted"] += 1
        except Exception as exc:
            # enrich_account already swallows internally, but be defensive.
            logger.error("Enrichment failed for account_id=%s: %s", account_id, exc)
            stats["enrichments_failed"] += 1


# ─── Phase 4: generate summaries ──────────────────────────────────────────────


async def _list_person_ids_for_summary(
    organization_id: Optional[str], limit: Optional[int]
) -> list[str]:
    async with get_postgres_session() as session:
        conditions = [PeopleProfile.account_domain.isnot(None)]
        if organization_id:
            conditions.append(PeopleProfile.organization_id == organization_id)

        query = (
            select(PeopleProfile.id)
            .where(and_(*conditions))
            .order_by(PeopleProfile.last_seen_at.desc().nullslast())
        )
        if limit is not None:
            query = query.limit(limit)
        result = await session.execute(query)
        return [str(row[0]) for row in result.all()]


async def _list_account_ids_for_summary(
    organization_id: Optional[str], limit: Optional[int]
) -> list[str]:
    async with get_postgres_session() as session:
        conditions = []
        if organization_id:
            conditions.append(Account.organization_id == organization_id)

        query = select(Account.id)
        if conditions:
            query = query.where(and_(*conditions))
        query = query.order_by(Account.last_seen_at.desc().nullslast())
        if limit is not None:
            query = query.limit(limit)
        result = await session.execute(query)
        return [str(row[0]) for row in result.all()]


async def phase_4_summaries(
    *,
    organization_id: Optional[str],
    limit: Optional[int],
    dry_run: bool,
    verbose: bool,
    stats: dict,
) -> None:
    logger.info("[Phase 4] Generating per-person and per-account summaries ...")
    svc = get_account_service()

    person_ids = await _list_person_ids_for_summary(organization_id, limit)
    for person_id in person_ids:
        if verbose:
            print(f"  [person-summary] person_id={person_id}")
        if dry_run:
            stats["person_summaries_attempted"] += 1
            continue
        try:
            await svc.generate_person_summary(person_id)
            stats["person_summaries_attempted"] += 1
        except Exception as exc:
            logger.error(
                "Person summary failed for person_id=%s: %s", person_id, exc
            )
            stats["person_summaries_failed"] += 1

    account_ids = await _list_account_ids_for_summary(organization_id, limit)
    for account_id in account_ids:
        if verbose:
            print(f"  [account-summary] account_id={account_id}")
        if dry_run:
            stats["account_summaries_attempted"] += 1
            continue
        try:
            await svc.generate_account_summary(account_id)
            stats["account_summaries_attempted"] += 1
        except Exception as exc:
            logger.error(
                "Account summary failed for account_id=%s: %s", account_id, exc
            )
            stats["account_summaries_failed"] += 1


# ─── Main ─────────────────────────────────────────────────────────────────────


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Backfill the Accounts feature: populate people_profiles.account_domain, "
            "create/recompute accounts rows, enrich via Exa, and generate summaries."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=True,
        help="Default ON. Print proposed changes without writing.",
    )
    parser.add_argument(
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help="Actually run all enabled phases.",
    )
    parser.add_argument(
        "--organization-id",
        default=None,
        help="Restrict to a single organization (UUID).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Cap the number of rows processed in each phase (for testing).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="Print one line per row processed.",
    )
    parser.add_argument(
        "--skip-enrichment",
        action="store_true",
        default=False,
        help="Skip phase 3 (Exa company enrichment).",
    )
    parser.add_argument(
        "--skip-summaries",
        action="store_true",
        default=False,
        help="Skip phase 4 (Claude per-person + per-account summaries).",
    )
    return parser


async def _async_main(args: argparse.Namespace) -> None:
    stats = {
        "people_scanned": 0,
        "people_updated": 0,
        "people_skipped_already_set": 0,
        "people_skipped_free_provider": 0,
        "people_failed": 0,
        "domain_pairs_found": 0,
        "accounts_upserted": 0,
        "accounts_failed": 0,
        "enrichments_attempted": 0,
        "enrichments_failed": 0,
        "person_summaries_attempted": 0,
        "person_summaries_failed": 0,
        "account_summaries_attempted": 0,
        "account_summaries_failed": 0,
    }

    await phase_1_populate_account_domain(
        organization_id=args.organization_id,
        limit=args.limit,
        dry_run=args.dry_run,
        verbose=args.verbose,
        stats=stats,
    )

    await phase_2_upsert_accounts(
        organization_id=args.organization_id,
        limit=args.limit,
        dry_run=args.dry_run,
        verbose=args.verbose,
        stats=stats,
    )

    if not args.skip_enrichment:
        await phase_3_enrich(
            organization_id=args.organization_id,
            limit=args.limit,
            dry_run=args.dry_run,
            verbose=args.verbose,
            stats=stats,
        )
    else:
        logger.info("[Phase 3] Skipped (--skip-enrichment)")

    if not args.skip_summaries:
        await phase_4_summaries(
            organization_id=args.organization_id,
            limit=args.limit,
            dry_run=args.dry_run,
            verbose=args.verbose,
            stats=stats,
        )
    else:
        logger.info("[Phase 4] Skipped (--skip-summaries)")

    _print_summary(stats, args.dry_run)


def main() -> None:
    parser = _build_arg_parser()
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    asyncio.run(_async_main(args))


if __name__ == "__main__":
    main()
