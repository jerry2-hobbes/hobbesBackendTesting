-- Add review_summaries column for the Review & Verify step in onboarding interviews.
-- Stores per-topic narrative summaries that users can review and edit before finalizing.
ALTER TABLE onboarding_interviewer_sessions ADD COLUMN review_summaries JSONB;
