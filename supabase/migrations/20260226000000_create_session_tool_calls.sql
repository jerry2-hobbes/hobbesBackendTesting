-- Migration: Create session_tool_calls table
-- Date: 2026-02-26
-- Description: Track individual tool invocations during live sessions

BEGIN;

CREATE TABLE IF NOT EXISTS session_tool_calls (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_recording_id UUID NULL REFERENCES session_recordings(id) ON DELETE CASCADE,
    call_id UUID NOT NULL,
    tool_name TEXT NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT,
    duration_ms INTEGER,
    inputs_json JSONB,
    outputs_json JSONB,
    metadata_json JSONB,
    sequence INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_session_tool_calls_session_recording_id ON session_tool_calls(session_recording_id);
CREATE INDEX IF NOT EXISTS idx_session_tool_calls_call_id ON session_tool_calls(call_id);
CREATE INDEX IF NOT EXISTS idx_session_tool_calls_tool_name ON session_tool_calls(tool_name);
CREATE INDEX IF NOT EXISTS idx_session_tool_calls_created_at ON session_tool_calls(created_at);

COMMIT;
