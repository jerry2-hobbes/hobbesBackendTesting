-- Migration: Add 'completion' to question_type CHECK constraint
-- This allows the interview engine to store completion messages

-- Drop the existing constraint
ALTER TABLE onboarding_interviewer_entries
DROP CONSTRAINT IF EXISTS onboarding_interviewer_entries_question_type_check;

-- Add new constraint with 'completion' included
ALTER TABLE onboarding_interviewer_entries
ADD CONSTRAINT onboarding_interviewer_entries_question_type_check
CHECK (question_type IN (
    'initial',
    'follow_up',
    'clarification',
    'transition',
    'completion'
));

COMMENT ON COLUMN onboarding_interviewer_entries.question_type IS 'Type of question/message: initial, follow_up, clarification, transition, completion';
