-- Migration: Harden session_tool_calls sequencing and validation
-- Date: 2026-02-26
-- Description: Add status/name constraints and uniqueness guarantees for per-session sequencing

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'session_tool_calls_status_check'
    ) THEN
        ALTER TABLE session_tool_calls
            ADD CONSTRAINT session_tool_calls_status_check
            CHECK (status IN ('success', 'error'));
    END IF;
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'session_tool_calls_tool_name_nonempty'
    ) THEN
        ALTER TABLE session_tool_calls
            ADD CONSTRAINT session_tool_calls_tool_name_nonempty
            CHECK (length(btrim(tool_name)) > 0);
    END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS idx_session_tool_calls_session_sequence_unique
    ON session_tool_calls(session_recording_id, sequence)
    WHERE session_recording_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_session_tool_calls_call_sequence_unique
    ON session_tool_calls(call_id, sequence)
    WHERE session_recording_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_session_tool_calls_session_status_sequence
    ON session_tool_calls(session_recording_id, status, sequence);

COMMIT;
