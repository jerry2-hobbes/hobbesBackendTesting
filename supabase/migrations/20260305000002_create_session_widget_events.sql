-- Migration: Create session_widget_events table
-- Date: 2026-03-05
-- Description: Track widget interaction events during live sessions

BEGIN;

CREATE TABLE IF NOT EXISTS session_widget_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_recording_id UUID NULL REFERENCES session_recordings(id) ON DELETE CASCADE,
    call_id UUID NOT NULL,
    event_type TEXT NOT NULL,
    metadata_json JSONB,
    sequence INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_session_widget_events_session_recording_id
    ON session_widget_events(session_recording_id);
CREATE INDEX IF NOT EXISTS idx_session_widget_events_call_id
    ON session_widget_events(call_id);
CREATE INDEX IF NOT EXISTS idx_session_widget_events_event_type
    ON session_widget_events(event_type);
CREATE INDEX IF NOT EXISTS idx_session_widget_events_created_at
    ON session_widget_events(created_at);

COMMIT;
