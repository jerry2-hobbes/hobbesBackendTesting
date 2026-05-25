-- Migration: Sales demo sessions shared state
-- Date: 2026-02-02
-- Description: Creates sales_demo_sessions table for cross-ECS-task session
--              sharing. Stores the full session model as JSONB so any task can
--              look up session state without in-memory storage.

-- ============================================================================
-- TABLE: sales_demo_sessions
-- ============================================================================
CREATE TABLE IF NOT EXISTS sales_demo_sessions (
    call_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Full session model serialized as JSONB (avoids normalizing nested
    -- objects like PresentationDeck, slides, VisitorCompanyContext, etc.)
    session_data JSONB NOT NULL,

    -- Timestamps
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_sales_demo_sessions_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_sales_demo_sessions_updated_at
    BEFORE UPDATE ON sales_demo_sessions
    FOR EACH ROW
    EXECUTE FUNCTION update_sales_demo_sessions_updated_at();

-- ============================================================================
-- RLS — This table is internal backend state only. The backend connects via
-- the service key which bypasses RLS entirely. No permissive policies are
-- added, so anon/authenticated roles are fully blocked.
-- ============================================================================
ALTER TABLE sales_demo_sessions ENABLE ROW LEVEL SECURITY;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE sales_demo_sessions IS 'Shared call session state for horizontal ECS scaling. Sessions are short-lived (minutes) and can be periodically cleaned up.';
COMMENT ON COLUMN sales_demo_sessions.session_data IS 'Full session model serialized as JSON. Includes metadata, presentation slides, visitor context, etc.';
