ALTER TABLE session_recordings
    ADD COLUMN IF NOT EXISTS source_environment TEXT;

UPDATE session_recordings
SET source_environment = 'production'
WHERE source_environment IS NULL;

ALTER TABLE session_recordings
    ALTER COLUMN source_environment SET DEFAULT 'production',
    ALTER COLUMN source_environment SET NOT NULL;

ALTER TABLE session_recordings
    DROP CONSTRAINT IF EXISTS session_recordings_source_environment_check;

ALTER TABLE session_recordings
    ADD CONSTRAINT session_recordings_source_environment_check
    CHECK (source_environment IN ('production', 'staging'));

COMMENT ON COLUMN session_recordings.source_environment IS
    'Environment the public demo session originated from: production or staging. Defaults to production for historical and non-staging sessions.';

CREATE INDEX IF NOT EXISTS idx_session_recordings_org_source_env_start
    ON session_recordings(organization_id, source_environment, start_time DESC);
