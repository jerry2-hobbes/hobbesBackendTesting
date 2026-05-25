#!/usr/bin/env python3
"""
Populate the features and use_cases fields for existing sales agents.

This script uses the ConfigGenerationService (Gemini with search grounding) to populate
the features and use_cases columns for agents that have a generation_input_url
but don't yet have features populated.

Usage (from backend/):
    # Via Docker (connects to Supabase DB):
    docker compose exec fastapi python -m scripts.populate_features_use_cases

    # List agents and their field status:
    docker compose exec fastapi python -m scripts.populate_features_use_cases --list

    # Update a specific agent:
    docker compose exec fastapi python -m scripts.populate_features_use_cases --agent-id <uuid>

    # Dry-run (show what would be updated without making changes):
    docker compose exec fastapi python -m scripts.populate_features_use_cases --dry-run
"""

import asyncio
import os
import sys
import argparse
import json
import logging
from pathlib import Path
from uuid import uuid4, UUID
from typing import Optional

# Add backend to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Load environment
from dotenv import load_dotenv
here = Path(__file__).resolve()
for p in [here.parents[2] / ".env", here.parents[1] / ".env"]:
    if p.exists():
        load_dotenv(dotenv_path=str(p))
        break

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


async def get_db_session():
    """Create a database session."""
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from sqlalchemy.orm import sessionmaker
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
    engine = create_async_engine(
        url, echo=False, pool_pre_ping=True,
        connect_args={
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
        },
    )
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


async def list_agents():
    """List all agents with their features/use_cases status."""
    from sqlalchemy import text

    engine, factory = await get_db_session()

    try:
        async with factory() as session:
            result = await session.execute(text("""
                SELECT sa.id, sapc.company_name, sa.generation_input_url,
                       sapc.features, sapc.use_cases,
                       o.name AS org_name
                FROM sales_agents sa
                LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id
                LEFT JOIN organizations o ON sa.organization_id = o.id
                ORDER BY sa.created_at DESC
            """))
            agents = result.mappings().all()

            print(f"\n{'='*80}")
            print(f"Sales Agents - Features/Use Cases Status")
            print(f"{'='*80}\n")

            needs_update = 0
            for i, a in enumerate(agents, 1):
                company = a.get("company_name") or a.get("org_name") or "Unknown"
                url = a.get("generation_input_url") or "No URL"
                has_features = "✓" if a.get("features") else "✗"
                has_use_cases = "✓" if a.get("use_cases") else "✗"

                if not a.get("features") and a.get("generation_input_url"):
                    needs_update += 1

                print(f"  {i}. {company}")
                print(f"     ID: {a['id']}")
                print(f"     URL: {url}")
                print(f"     Features: {has_features}  Use Cases: {has_use_cases}")
                print()

            print(f"Summary: {needs_update} agents need features/use_cases populated")
    finally:
        try:
            await engine.dispose()
        except Exception:
            pass


async def update_agent_fields(agent_id: str, dry_run: bool = False):
    """Update the features/use_cases fields for an agent using Gemini research."""
    from sqlalchemy import text
    from services.gemini_service import GeminiService

    engine, factory = await get_db_session()

    try:
        async with factory() as session:
            # Fetch agent
            result = await session.execute(text(
                "SELECT sa.id, sapc.company_name, sa.generation_input_url, sapc.features, sapc.use_cases "
                "FROM sales_agents sa "
                "LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id "
                "WHERE sa.id = :id"
            ), {"id": agent_id})
            agent = result.mappings().first()

            if not agent:
                print(f"Agent {agent_id} not found")
                return False

            url = agent.get("generation_input_url")
            if not url:
                print(f"Agent {agent_id} has no generation_input_url, skipping")
                return False

            # Extract domain from URL
            from urllib.parse import urlparse
            parsed = urlparse(url if url.startswith("http") else f"https://{url}")
            domain = parsed.netloc or parsed.path

            print(f"\nResearching {agent.get('company_name', 'Unknown')} ({domain})...")

            if dry_run:
                print(f"  [DRY RUN] Would research {domain} and update features/use_cases")
                return True

            # Use Gemini to research
            gemini = GeminiService()
            research = gemini.research_company_from_url(domain)

            if not research:
                print(f"  Research failed for {domain}")
                return False

            # Extract features from 'what_they_do' research
            what_they_do = research.get("what_they_do", "")

            # Store just the raw content — no domain prefix
            features_text = what_they_do if what_they_do and what_they_do != "Not specified" else None
            use_cases_text = research.get('primary_users', '')
            if use_cases_text == 'Not specified':
                use_cases_text = None

            # Update in DB
            update_parts = []
            params = {"id": agent_id}

            if features_text:
                update_parts.append("features = :features")
                params["features"] = features_text
            if use_cases_text:
                update_parts.append("use_cases = :use_cases")
                params["use_cases"] = use_cases_text

            if not update_parts:
                print(f"  No useful data extracted for {domain}")
                return False

            await session.execute(
                text(
                    f"UPDATE sales_agent_prompt_configs SET {', '.join(update_parts)} "
                    "WHERE sales_agent_id = :id"
                ),
                params
            )
            await session.commit()

            if features_text:
                print(f"  ✓ Updated features ({len(features_text)} chars)")
            if use_cases_text:
                print(f"  ✓ Updated use_cases ({len(use_cases_text)} chars)")

            return True

    finally:
        try:
            await engine.dispose()
        except Exception:
            pass


async def populate_all(dry_run: bool = False):
    """Populate features/use_cases for all agents that need it."""
    from sqlalchemy import text

    engine, factory = await get_db_session()

    try:
        async with factory() as session:
            result = await session.execute(text("""
                SELECT sa.id, sapc.company_name, sa.generation_input_url
                FROM sales_agents sa
                LEFT JOIN sales_agent_prompt_configs sapc ON sapc.sales_agent_id = sa.id
                WHERE sa.generation_input_url IS NOT NULL
                  AND sapc.features IS NULL
                ORDER BY sa.created_at DESC
            """))
            agents = result.mappings().all()

        if not agents:
            print("All agents already have features populated!")
            return

        print(f"Found {len(agents)} agents needing features/use_cases update")

        success = 0
        for i, agent in enumerate(agents, 1):
            print(f"\n[{i}/{len(agents)}] {agent.get('company_name', 'Unknown')}")
            try:
                if await update_agent_fields(str(agent["id"]), dry_run=dry_run):
                    success += 1
            except Exception as e:
                print(f"  ✗ Error: {e}")

        print(f"\nDone: {success}/{len(agents)} agents updated")

    finally:
        try:
            await engine.dispose()
        except Exception:
            pass


async def main():
    parser = argparse.ArgumentParser(description="Populate features/use_cases for sales agents")
    parser.add_argument("--list", action="store_true", help="List agents and their field status")
    parser.add_argument("--agent-id", help="Update a specific agent by ID")
    parser.add_argument("--all", action="store_true", help="Update all agents missing features")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be updated without making changes")
    args = parser.parse_args()

    if args.list:
        await list_agents()
    elif args.agent_id:
        await update_agent_fields(args.agent_id, dry_run=args.dry_run)
    elif args.all:
        await populate_all(dry_run=args.dry_run)
    else:
        parser.print_help()
        print("\nExamples:")
        print("  python -m scripts.populate_features_use_cases --list")
        print("  python -m scripts.populate_features_use_cases --all")
        print("  python -m scripts.populate_features_use_cases --agent-id <uuid>")
        print("  python -m scripts.populate_features_use_cases --all --dry-run")


if __name__ == "__main__":
    asyncio.run(main())
