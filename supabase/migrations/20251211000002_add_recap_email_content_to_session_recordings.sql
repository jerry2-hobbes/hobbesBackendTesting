-- Add recap_email_content field to session_recordings table
-- This field stores the actual email summary content that was sent to the user

ALTER TABLE session_recordings
ADD COLUMN recap_email_content TEXT NULL;

COMMENT ON COLUMN session_recordings.recap_email_content IS 'The actual email summary content that was sent to the user for this session. NULL if no recap email was sent.';
