-- Add suggestion_selection_type column to track whether suggestions are single or multi-select
ALTER TABLE onboarding_interviewer_entries
  ADD COLUMN IF NOT EXISTS suggestion_selection_type TEXT;
