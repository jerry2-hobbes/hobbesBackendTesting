"""Get sample organizations for testing."""
import asyncio
import os
import asyncpg

async def run():
    host = os.getenv('SUPABASE_DB_HOST')
    user = os.getenv('SUPABASE_DB_USER')
    password = os.getenv('SUPABASE_DB_PASSWORD')
    port = int(os.getenv('SUPABASE_DB_PORT', '6543'))
    database = os.getenv('SUPABASE_DB_NAME', 'postgres')
    
    conn = await asyncpg.connect(
        host=host, user=user, password=password, 
        port=port, database=database, 
        statement_cache_size=0
    )
    
    # Get organizations
    result = await conn.fetch(
        'SELECT id, name FROM organizations WHERE name IS NOT NULL LIMIT 5'
    )
    
    print('Available organizations:')
    for row in result:
        org_id = str(row["id"])[:8]
        name = row["name"]
        print(f'  - {org_id}... | {name}')
    
    if result:
        first_org = result[0]
        print(f'\nFirst org full ID: {first_org["id"]}')
    
    await conn.close()

if __name__ == "__main__":
    asyncio.run(run())
