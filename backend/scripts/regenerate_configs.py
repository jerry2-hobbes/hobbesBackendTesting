"""
Re-run config generation for existing agents to populate new fields.

Usage:
    docker compose exec fastapi python -m scripts.regenerate_configs [--list] [--agent-id <id>] [--all]

    --list          List all agents and their current field status
    --agent-id <id> Regenerate config for a specific agent (by agent UUID)
    --all           Regenerate config for ALL agents that have a website URL
    --dry-run       Show what would be regenerated without actually doing it
"""

import asyncio
import argparse
import logging
import os
import sys
from uuid import UUID, uuid4

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


def _create_engine():
    """Create a standalone async engine (bypasses database_service / _ensure_tables_exist)."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.engine import URL

    db_host = os.getenv("SUPABASE_DB_HOST")
    db_port = os.getenv("SUPABASE_DB_PORT", "6543")
    db_name = os.getenv("SUPABASE_DB_NAME", "postgres")
    db_user = os.getenv("SUPABASE_DB_USER")
    db_password = os.getenv("SUPABASE_DB_PASSWORD")

    if not all([db_host, db_user, db_password]):
        raise RuntimeError("Missing SUPABASE_DB_* env vars.")

    url = URL.create(
        drivername="postgresql+asyncpg",
        username=db_user, password=db_password,
        host=db_host, port=int(db_port), database=db_name,
    )
    return create_async_engine(
        url, echo=False, pool_pre_ping=True,
        connect_args={
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
        },
    )


def _create_session_factory(engine):
    """Create a session factory from an engine."""
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import sessionmaker
    return sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def list_agents():
    """List all agents with their current new field status."""
    from sqlalchemy import text

    engine = _create_engine()
    factory = _create_session_factory(engine)

    try:
        async with factory() as session:
            result = await session.execute(text("""
                SELECT sa.id, sapc.agent_name, sapc.company_name, sa.organization_id,
                       sapc.pricing_summary, sapc.pricing_disclosure_status,
                       sapc.competitor_positioning, sapc.icp_criteria,
                       sa.generation_input_url, sa.generation_status
                FROM sales_agents sa
                LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id
                ORDER BY sapc.agent_name
            """))
            rows = result.fetchall()

            if not rows:
                print("No agents found.")
                return

            print(f"\n{'='*80}")
            print(f"Found {len(rows)} agents:")
            print(f"{'='*80}\n")

            for r in rows:
                agent_id, agent_name, company_name, org_id = r[0], r[1], r[2], r[3]
                pricing, disclosure, competitors, icp = r[4], r[5], r[6], r[7]
                website_url, gen_status = r[8], r[9]

                new_fields_populated = sum(1 for f in [pricing, disclosure, competitors, icp] if f)

                print(f"Agent: {agent_name} ({company_name})")
                print(f"  ID: {agent_id}")
                print(f"  Org ID: {org_id}")
                print(f"  Website URL: {website_url or '(none)'}")
                print(f"  Generation status: {gen_status or '(never run)'}")
                print(f"  New fields populated: {new_fields_populated}/4")
                print(f"    pricing_summary: {'✓' if pricing else '✗'} {(pricing[:60] + '...') if pricing else ''}")
                print(f"    pricing_disclosure_status: {'✓' if disclosure else '✗'} {disclosure or ''}")
                print(f"    competitor_positioning: {'✓' if competitors else '✗'} {(competitors[:60] + '...') if competitors else ''}")
                print(f"    icp_criteria: {'✓' if icp else '✗'} {(icp[:60] + '...') if icp else ''}")
                print()
    finally:
        await engine.dispose()


async def regenerate_agent(agent_id: str = None, all_agents: bool = False, dry_run: bool = False):
    """Regenerate config for specified agent(s)."""
    from sqlalchemy import text

    engine = _create_engine()
    factory = _create_session_factory(engine)

    try:
        async with factory() as session:
            if agent_id:
                result = await session.execute(text("""
                    SELECT sa.id, sapc.agent_name, sapc.company_name, sa.organization_id,
                           sa.generation_input_url
                    FROM sales_agents sa
                    LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id
                    WHERE sa.id = :agent_id
                """), {"agent_id": agent_id})
                rows = result.fetchall()
            elif all_agents:
                result = await session.execute(text("""
                    SELECT sa.id, sapc.agent_name, sapc.company_name, sa.organization_id,
                           sa.generation_input_url
                    FROM sales_agents sa
                    LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id
                    WHERE sa.generation_input_url IS NOT NULL
                    ORDER BY sapc.agent_name
                """))
                rows = result.fetchall()
            else:
                print("Error: specify --agent-id <id> or --all")
                return

            if not rows:
                print("No matching agents found (or no agents have a website URL set).")
                return

            print(f"\n{'='*80}")
            print(f"{'DRY RUN - ' if dry_run else ''}Regenerating config for {len(rows)} agent(s)")
            print(f"{'='*80}\n")

            for r in rows:
                aid, agent_name, company_name, org_id, website_url = r[0], r[1], r[2], r[3], r[4]

                if not website_url:
                    print(f"⚠ Skipping {agent_name} ({company_name}) - no website URL")
                    continue

                print(f"{'[DRY RUN] ' if dry_run else ''}Regenerating: {agent_name} ({company_name})")
                print(f"  Org ID: {org_id}")
                print(f"  Website: {website_url}")

                if dry_run:
                    print(f"  → Would call Gemini to research {website_url}")
                    print()
                    continue

                try:
                    from sales_agents.config_generation_service import SalesAgentConfigGeneratorService

                    service = SalesAgentConfigGeneratorService()

                    print(f"  → Calling Gemini with search grounding...")

                    # Gather presentation context
                    presentation_text = await service._gather_presentation_context(
                        UUID(str(org_id)), None, session
                    )

                    # Generate with Gemini
                    generated_config, token_usage = await service._generate_with_gemini(
                        company_website_url=website_url,
                        presentation_text=presentation_text
                    )

                    # Apply config fields directly via SQL (bypass ORM _ensure_tables)
                    update_fields = {
                        k: v for k, v in generated_config.items()
                        if k in service.SALES_AGENT_FIELDS and v is not None
                    }

                    # Build SET clause
                    set_parts = [f"{k} = :{k}" for k in update_fields]
                    set_parts.append("generation_status = 'completed'")
                    set_clause = ", ".join(set_parts)

                    await session.execute(
                        text(f"UPDATE sales_agents SET {set_clause} WHERE organization_id = :org_id"),
                        {**update_fields, "org_id": str(org_id)}
                    )
                    await session.commit()

                    # Show results for new fields
                    print(f"  ✓ Generation complete!")
                    if token_usage:
                        print(f"  Tokens: {token_usage.get('total_token_count', 'N/A')}")
                    print(f"  pricing_summary: {generated_config.get('pricing_summary', 'N/A')}")
                    print(f"  pricing_disclosure_status: {generated_config.get('pricing_disclosure_status', 'N/A')}")
                    print(f"  competitor_positioning: {generated_config.get('competitor_positioning', 'N/A')}")
                    print(f"  icp_criteria: {generated_config.get('icp_criteria', 'N/A')}")
                    print()

                except Exception as e:
                    print(f"  ✗ FAILED: {e}")
                    logger.error(f"Generation failed for {agent_name}", exc_info=True)
                    await session.rollback()
                    print()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Regenerate sales agent configs")
    parser.add_argument("--list", action="store_true", help="List all agents and their field status")
    parser.add_argument("--agent-id", type=str, help="Regenerate for a specific agent UUID")
    parser.add_argument("--all", action="store_true", help="Regenerate for all agents with a website URL")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done without actually doing it")

    args = parser.parse_args()

    if args.list:
        asyncio.run(list_agents())
    elif args.agent_id or args.all:
        asyncio.run(regenerate_agent(agent_id=args.agent_id, all_agents=args.all, dry_run=args.dry_run))
    else:
        # Default to list
        print("No action specified. Use --list, --agent-id <id>, or --all\n")
        parser.print_help()


if __name__ == "__main__":
    main()
