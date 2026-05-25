Supabase migrations: capturing new tables

Overview
- You restored DBs to baseline; now capture only the new tables/changes from this branch as Supabase migrations, remove Alembic scripts, and keep the seed script in `backend/scripts`.

One-time setup
- Install Supabase CLI and log in: `supabase --version`, `supabase login`.
- Initialize project if not already: `supabase init` (creates `supabase/config.toml`, `supabase/migrations/`).

Generate migration for new tables
1) Start local dev DB: `supabase start`.
2) Reset local to migrations state: `supabase db reset` (applies none or baseline if present).
3) Create your new tables in the local DB so diff can detect them. Options:
   - Option A (SQLAlchemy): Set env vars for local DB (from `supabase status`), then run a small snippet that calls `Base.metadata.create_all()` or run the existing seeder with `--no-data` variant if available.
   - Option B (Raw SQL): Apply your schema SQL for new tables using `psql`.
4) Create migration: `supabase db diff -f 0001_new_tables --schema public` (add more `--schema` flags as needed).
5) Inspect the generated SQL in `supabase/migrations/*_0001_new_tables.sql`.
6) Test: `supabase db reset` then run app/tests to verify.

Push to environments
- Staging: `supabase link --project-ref <STAGING_REF>` then `supabase db push`.
- Prod (when ready): `supabase link --project-ref <PROD_REF>` then `supabase db push`.

Notes
- Only include intended schemas (e.g., `public`); avoid Supabase-managed schemas unless intentional.
- Always review diff SQL for unintended drops/changes.
- Keep Alembic dependency if code uses it, but remove Alembic scripts/dir to avoid drift with Supabase migrations.

