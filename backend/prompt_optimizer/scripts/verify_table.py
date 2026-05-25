"""Verify table and refresh PostgREST schema."""
import asyncio
import os
import asyncpg

async def run():
    host = os.getenv('SUPABASE_DB_HOST')
    user = os.getenv('SUPABASE_DB_USER')
    password = os.getenv('SUPABASE_DB_PASSWORD')
    port = int(os.getenv('SUPABASE_DB_PORT', '6543'))
    database = os.getenv('SUPABASE_DB_NAME', 'postgres')
    
    # Disable statement caching for pgbouncer compatibility
    conn = await asyncpg.connect(
        host=host, user=user, password=password, 
        port=port, database=database,
        statement_cache_size=0
    )
    
    # Verify table structure
    result = await conn.fetch("""
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns 
        WHERE table_name = 'prompt_optimization_runs'
        ORDER BY ordinal_position
    """)
    
    print(f'Table has {len(result)} columns:')
    for row in result:
        col = row["column_name"]
        dtype = row["data_type"]
        nullable = "nullable" if row["is_nullable"] == "YES" else "not null"
        print(f'  - {col}: {dtype} ({nullable})')
    
    # Refresh PostgREST schema cache via NOTIFY
    await conn.execute("NOTIFY pgrst, 'reload schema'")
    print('\nSchema reload notification sent to PostgREST')
    
    await conn.close()
    print('Done!')

if __name__ == "__main__":
    asyncio.run(run())
