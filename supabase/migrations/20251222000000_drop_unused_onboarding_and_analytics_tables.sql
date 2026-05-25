-- Drop unused onboarding, analytics, and integration tables
-- These tables are no longer referenced in the codebase after cleanup

-- Drop onboarding tables (foreign key dependencies first)
DROP TABLE IF EXISTS onboarding_step_completions CASCADE;
DROP TABLE IF EXISTS onboarding_user_responses CASCADE;
DROP TABLE IF EXISTS onboarding_flow_questions CASCADE;
DROP TABLE IF EXISTS onboarding_steps CASCADE;
DROP TABLE IF EXISTS onboarding_conditions CASCADE;
DROP TABLE IF EXISTS onboarding_flow_versions CASCADE;
DROP TABLE IF EXISTS onboarding_user_sessions CASCADE;
DROP TABLE IF EXISTS onboarding_questions CASCADE;
DROP TABLE IF EXISTS onboarding_flows CASCADE;

-- Drop analytics and metadata tables
DROP TABLE IF EXISTS generated_reports CASCADE;
DROP TABLE IF EXISTS dom_recording_metadata CASCADE;

-- Drop integration tables
DROP TABLE IF EXISTS slack_integrations CASCADE;
