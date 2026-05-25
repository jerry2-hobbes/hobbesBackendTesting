alter table if exists public.sales_agents
  add column if not exists demo_slug text;

with slug_candidates as (
  select
    sa.id as sales_agent_id,
    trim(
      both '-' from regexp_replace(lower(o.name), '[^a-z0-9]+', '-', 'g')
    ) as base_slug
  from public.sales_agents sa
  join public.organizations o on o.id = sa.organization_id
  where sa.demo_slug is null
),
slug_ranked as (
  select
    sales_agent_id,
    case
      when base_slug = '' then null
      when row_number() over (partition by base_slug order by sales_agent_id) = 1
        then base_slug
      else base_slug || '-' || row_number() over (partition by base_slug order by sales_agent_id)
    end as demo_slug
  from slug_candidates
)
update public.sales_agents sa
set demo_slug = sr.demo_slug
from slug_ranked sr
where sa.id = sr.sales_agent_id
  and sr.demo_slug is not null;

create unique index if not exists sales_agents_demo_slug_unique
  on public.sales_agents (demo_slug)
  where demo_slug is not null;
