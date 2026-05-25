-- Create API keys table for public Ask Org API access
create extension if not exists pgcrypto;

create table if not exists public.api_keys (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references public.organizations (id) on delete cascade,
  key_hash text not null unique,
  label text null,
  scopes text[] not null default array['org_ask:read']::text[],
  active boolean not null default true,
  rate_limit_per_min integer null,
  created_at timestamptz not null default now(),
  last_used_at timestamptz null
);

comment on table public.api_keys is 'Hashed API keys scoped to an organization for external API access';
comment on column public.api_keys.key_hash is 'SHA-256 hash of the raw API key (with optional salt); raw key is never stored';
comment on column public.api_keys.scopes is 'List of scopes; e.g., org_ask:read';

-- Helpful indexes
create index if not exists idx_api_keys_org on public.api_keys (organization_id);
create index if not exists idx_api_keys_last_used on public.api_keys (last_used_at);

-- Enable Row Level Security and default deny
alter table public.api_keys enable row level security;

-- No policies by default to prevent client access via anon keys
-- (service role bypasses RLS; backend should use service role for key management)

