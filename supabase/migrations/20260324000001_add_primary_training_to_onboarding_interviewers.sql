alter table onboarding_interviewers
add column if not exists is_primary boolean not null default false;

with ranked_active as (
    select
        id,
        row_number() over (
            partition by organization_id
            order by updated_at desc nulls last, created_at desc nulls last, id desc
        ) as row_num
    from onboarding_interviewers
    where is_active = true
)
update onboarding_interviewers interviewer
set is_primary = ranked_active.row_num = 1
from ranked_active
where interviewer.id = ranked_active.id;

update onboarding_interviewers
set is_primary = false
where is_active = false;

create unique index if not exists onboarding_interviewers_one_active_primary_per_org_idx
on onboarding_interviewers (organization_id)
where is_primary = true and is_active = true;
