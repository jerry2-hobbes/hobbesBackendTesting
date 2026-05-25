-- Add 'reviewing' to the allowed phase values for onboarding_interviewer_sessions
ALTER TABLE onboarding_interviewer_sessions
  DROP CONSTRAINT onboarding_interviewer_sessions_phase_check;

ALTER TABLE onboarding_interviewer_sessions
  ADD CONSTRAINT onboarding_interviewer_sessions_phase_check
  CHECK (phase IN (
    'asset_upload',
    'processing',
    'planning',
    'interviewing',
    'reviewing',
    'generating',
    'completed',
    'failed'
  ));
