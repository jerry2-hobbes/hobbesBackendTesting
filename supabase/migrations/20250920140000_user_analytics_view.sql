-- Materialized view for quick user profile queries
-- Joins user_rows with user_tags_core to present a denormalized snapshot

CREATE MATERIALIZED VIEW IF NOT EXISTS public.user_profile_view AS
SELECT
  ur.organization_id,
  ur.user_id,
  ur.external_id,
  ur.email,
  ur.full_name,
  ur.username,
  ur.phone,
  ur.first_seen_at,
  ur.last_seen_at,
  ur.signup_date,
  ur.plan,
  ur.role,
  ur.device_primary,
  ur.browser_primary,
  ur.country,
  ur.region,
  ur.timezone,
  ur.is_active,
  ur.sessions_30d,
  ur.active_days_30d,
  ur.avg_session_duration_30d,
  ur.adoption_score_30d,
  ur.friction_score_30d,
  ur.churn_risk_score,
  ur.taxonomy_version,
  ur.generated_at,
  ur.created_at,
  ur.updated_at,
  ut.top_intents,
  ut.top_frictions,
  ut.top_surfaces,
  ut.signup_day AS tags_signup_day,
  ut.signup_month AS tags_signup_month,
  ut.last_seen_day AS tags_last_seen_day,
  ut.last_seen_month AS tags_last_seen_month
FROM public.user_rows ur
LEFT JOIN public.user_tags_core ut
  ON ur.organization_id = ut.organization_id AND ur.user_id = ut.user_id;

-- Unique index required for CONCURRENT refreshes
CREATE UNIQUE INDEX IF NOT EXISTS idx_user_profile_view_unique
  ON public.user_profile_view (organization_id, user_id);

