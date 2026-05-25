create table if not exists public.custom_domains (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references public.organizations(id) on delete cascade,
  domain text not null,
  cloudflare_hostname_id text,
  status text not null default 'pending',
  cloudflare_status text,
  failure_reason text,
  last_checked_at timestamptz,
  created_at timestamptz not null default timezone('utc'::text, now()),
  updated_at timestamptz not null default timezone('utc'::text, now())
);

create unique index if not exists custom_domains_organization_id_unique
  on public.custom_domains (organization_id);

create unique index if not exists custom_domains_domain_unique
  on public.custom_domains (domain);

create unique index if not exists custom_domains_cloudflare_hostname_id_unique
  on public.custom_domains (cloudflare_hostname_id)
  where cloudflare_hostname_id is not null;
