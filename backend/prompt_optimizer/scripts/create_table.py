"""
Quick migration script to create the table.
"""

import asyncio
import os
from sqlalchemy import text

MIGRATION_SQL = """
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

INDEX_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_org_id ON prompt_optimization_runs(organization_id);",
    "CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_status ON prompt_optimization_runs(status);",
    "CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_created_at ON prompt_optimization_runs(created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_prompt_name ON prompt_optimization_runs(prompt_name);",
]

async def main():
    from db.postgres.postgres_session import get_postgres_session
    
    print("Creating table...")
    async with get_postgres_session() as session:
        # Create table
        await session.execute(text(MIGRATION_SQL))
        await session.commit()
        print("✅ Table created")
        
        # Create indexes
        print("Creating indexes...")
        for idx_sql in INDEX_SQL:
            await session.execute(text(idx_sql))
        await session.commit()
        print("✅ Indexes created")
        
        # Verify
        result = await session.execute(text("SELECT COUNT(*) FROM prompt_optimization_runs"))
        count = result.scalar()
        print(f"✅ Table ready! Current rows: {count}")

if __name__ == "__main__":
    asyncio.run(main())
