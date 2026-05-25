-- Add synthesis column for cross-document synthesized understanding
ALTER TABLE onboarding_interviewers ADD COLUMN IF NOT EXISTS synthesis JSONB;
