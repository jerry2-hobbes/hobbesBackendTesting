-- Add send_recap_email field to session_recordings table
-- This field indicates whether the user opted in to receive a recap email for this session

ALTER TABLE session_recordings
ADD COLUMN send_recap_email BOOLEAN DEFAULT false;

COMMENT ON COLUMN session_recordings.send_recap_email IS 'Whether the user opted in to receive a recap email for this session. Set from the start call request.';
