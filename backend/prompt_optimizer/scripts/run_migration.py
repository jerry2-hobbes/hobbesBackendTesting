"""
Run database migration for prompt_optimization_runs table.

Usage:
    python -m prompt_optimizer.scripts.run_migration
"""

import os
import sys
import asyncio
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


MIGRATION_SQL = """
-- Create prompt optimization tracking table
CREATE TABLE IF NOT EXISTS prompt_optimization_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL,
    prompt_name TEXT NOT NULL,
    run_started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    run_completed_at TIMESTAMP WITH TIME ZONE,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    last_trace_date TIMESTAMP WITH TIME ZONE,
    trace_count INTEGER DEFAULT 0,
    low_score_count INTEGER DEFAULT 0,
    trace_ids_processed JSONB DEFAULT '[]'::jsonb,
    evaluators_analyzed JSONB DEFAULT '{}'::jsonb,
    failure_patterns JSONB DEFAULT '[]'::jsonb,
    changes_proposed JSONB DEFAULT '[]'::jsonb,
    changes_summary TEXT,
    original_prompt_version TEXT,
    new_prompt_version TEXT,
    prompt_diff TEXT,
    config JSONB DEFAULT '{}'::jsonb,
    metadata JSONB DEFAULT '{}'::jsonb,
    created_by_user_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
"""

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_org_id ON prompt_optimization_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_status ON prompt_optimization_runs(status);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_created_at ON prompt_optimization_runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_prompt_name ON prompt_optimization_runs(prompt_name);
"""


async def run_migration_async():
    """Run the database migration using the postgres session."""
    from db.postgres.postgres_session import get_postgres_session
    from sqlalchemy import text
    
    print("\nRunning migration via PostgreSQL...")
    
    try:
        async with get_postgres_session() as session:
            # Create table
            print("   Creating table...")
            await session.execute(text(MIGRATION_SQL))
            await session.commit()
            
            # Create indexes
            print("   Creating indexes...")
            for stmt in INDEX_SQL.strip().split(";"):
                stmt = stmt.strip()
                if stmt:
                    await session.execute(text(stmt))
            await session.commit()
            
            # Verify table exists
            print("   Verifying...")
            result = await session.execute(
                text("SELECT COUNT(*) FROM prompt_optimization_runs")
            )
            count = result.scalar()
            print(f"  Table created successfully! (current rows: {count})")
            return True
            
    except Exception as e:
        print(f"  Error: {e}")
        return False


def run_migration_supabase():
    """Fallback to Supabase client check."""
    try:
        from supabase import create_client
    except ImportError:
        print("  supabase package not installed")
        return False
    
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_KEY")
    
    if not url or not key:
        return False
    
    print(f"\n  Checking Supabase: {url[:50]}...")
    
    try:
        client = create_client(url, key)
        result = client.table("prompt_optimization_runs").select("id").limit(1).execute()
        print(f"Table exists! (found {len(result.data)} records)")
        return True
    except Exception as e:
        if "does not exist" in str(e).lower() or "PGRST205" in str(e):
            print("Table does not exist")
        else:
            print(f"Error: {e}")
        return False


def main():
    print("\n" + "=" * 60)
    print("PROMPT OPTIMIZATION - DATABASE MIGRATION")
    print("=" * 60)
    
    # First, try Supabase check
    if run_migration_supabase():
        print("\nTable already exists!")
        print("=" * 60)
        return
    
    # Then try running migration via SQLAlchemy
    print("\nTable not found. Running migration...")
    
    try:
        success = asyncio.run(run_migration_async())
        if success:
            print("\nMigration completed successfully!")
        else:
            print("\nMigration may have failed")
    except Exception as e:
        print(f"\nMigration failed: {e}")
        print("\nManual SQL to run:")
        print("-" * 60)
        print(MIGRATION_SQL)
        print(INDEX_SQL)
        print("-" * 60)
    
    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
