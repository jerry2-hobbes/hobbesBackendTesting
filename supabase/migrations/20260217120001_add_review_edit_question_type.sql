-- Add 'review_edit' to the allowed question_type values for onboarding_interviewer_entries
ALTER TABLE onboarding_interviewer_entries
  DROP CONSTRAINT IF EXISTS onboarding_interviewer_entries_question_type_check;

ALTER TABLE onboarding_interviewer_entries
  ADD CONSTRAINT onboarding_interviewer_entries_question_type_check
  CHECK (question_type IN (
    'initial',
    'follow_up',
    'clarification',
    'transition',
    'completion',
    'review_edit'
  ));
