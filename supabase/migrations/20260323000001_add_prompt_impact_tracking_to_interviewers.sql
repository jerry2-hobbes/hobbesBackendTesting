ALTER TABLE onboarding_interviewers
  ADD COLUMN IF NOT EXISTS prompt_status TEXT;

ALTER TABLE onboarding_interviewers
  ADD COLUMN IF NOT EXISTS last_prompt_profile_version INTEGER;

ALTER TABLE onboarding_interviewers
  ADD COLUMN IF NOT EXISTS prompt_impact_summary JSONB;

ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS canonical_diff JSONB;

ALTER TABLE onboarding_interviewer_ingestion_batches
  ADD COLUMN IF NOT EXISTS prompt_impact JSONB;
