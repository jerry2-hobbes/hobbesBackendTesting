alter table public.generated_reports enable row level security;

create policy generated_reports_select_org_scope
    on public.generated_reports
    for select
    using (
        organization_id::text = coalesce(current_setting('request.jwt.claim.organization_id', true), '')
    );

create policy generated_reports_insert_service_only
    on public.generated_reports
    for insert
    with check (
        current_setting('request.jwt.claim.role', true) = 'service_role'
    );
