-- Migration: RLS for session_tool_calls
-- Date: 2026-02-26
-- Description: Enable RLS with service role access only (no user-facing policies)

BEGIN;

ALTER TABLE session_tool_calls ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Service role can manage session tool calls" ON session_tool_calls
    FOR ALL USING (true);

COMMIT;
