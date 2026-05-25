-- Migration: Create demo studio recording session tables
-- Date: 2026-03-24
-- Description: Stores managed Browserbase recording sessions and captured
--              interaction events for the in-product demo studio.

BEGIN;

-- ============================================================================
-- TABLE: demo_recording_sessions
-- ============================================================================
CREATE TABLE IF NOT EXISTS demo_recording_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    title TEXT,
    status TEXT NOT NULL DEFAULT 'launching',
    browserbase_session_id TEXT,
    browserbase_region TEXT,
    live_view_url TEXT,

    planned_walkthrough_json JSONB,

    raw_recording_path TEXT,
    raw_audio_path TEXT,
    raw_dom_recording_path TEXT,
    visible_start_ms INTEGER,

    completed_at TIMESTAMPTZ,
    error_message TEXT,
    organization_video_id UUID REFERENCES organization_videos(id) ON DELETE SET NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_org_created
    ON demo_recording_sessions(organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_creator
    ON demo_recording_sessions(created_by_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_status
    ON demo_recording_sessions(status);
CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_browserbase
    ON demo_recording_sessions(browserbase_session_id)
    WHERE browserbase_session_id IS NOT NULL;

-- ============================================================================
-- TABLE: demo_recording_events
-- ============================================================================
CREATE TABLE IF NOT EXISTS demo_recording_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    demo_recording_session_id UUID NOT NULL REFERENCES demo_recording_sessions(id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    relative_ms INTEGER NOT NULL DEFAULT 0,
    page_url TEXT,
    event_data JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_demo_recording_events_session_sequence
    ON demo_recording_events(demo_recording_session_id, sequence);
CREATE INDEX IF NOT EXISTS idx_demo_recording_events_session_created
    ON demo_recording_events(demo_recording_session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_demo_recording_events_type
    ON demo_recording_events(event_type);

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_demo_recording_sessions_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_demo_recording_sessions_updated_at
    ON demo_recording_sessions;

CREATE TRIGGER trigger_demo_recording_sessions_updated_at
    BEFORE UPDATE ON demo_recording_sessions
    FOR EACH ROW
    EXECUTE FUNCTION update_demo_recording_sessions_updated_at();

-- ============================================================================
-- RLS
-- ============================================================================
ALTER TABLE demo_recording_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE demo_recording_events ENABLE ROW LEVEL SECURITY;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE demo_recording_sessions IS 'Managed in-product demo recording sessions backed by Browserbase.';
COMMENT ON TABLE demo_recording_events IS 'Normalized interaction events captured during a managed demo recording session.';
COMMENT ON COLUMN demo_recording_sessions.status IS 'launching, active, processing, complete, or failed.';
COMMENT ON COLUMN demo_recording_events.relative_ms IS 'Milliseconds since the managed recording session started.';

COMMIT;
