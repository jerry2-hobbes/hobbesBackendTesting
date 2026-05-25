create table if not exists public.generated_reports (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references public.organizations(id) on delete cascade,
    prompt text not null,
    gamma_prompt text,
    output_format text not null,
    status text not null default 'pending',
    report_url text,
    gamma_url text,
    request_id text,
    error_message text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    completed_at timestamptz,
    constraint generated_reports_status_check
        check (status in ('pending', 'processing', 'completed', 'failed'))
);

create index if not exists generated_reports_org_created_idx
    on public.generated_reports (organization_id, created_at desc);
