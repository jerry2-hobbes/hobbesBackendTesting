-- Add corrections JSONB column to onboarding_interviewer_sessions
-- Stores session-scoped inline corrections from the knowledge sidebar.
-- Does NOT modify the interviewer's original synthesis.
ALTER TABLE onboarding_interviewer_sessions
ADD COLUMN IF NOT EXISTS corrections JSONB NOT NULL DEFAULT '{}';
