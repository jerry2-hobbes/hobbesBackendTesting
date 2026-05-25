-- Migration: Simplify onboarding interviewers with link-based flow
-- Date: 2026-02-12
-- Description: Create onboarding_interviewers table (the "link entity"),
--              add interviewer_id + interviewee fields to sessions,
--              add suggested_answers to entries.

-- ============================================================================
-- 1. ONBOARDING INTERVIEWERS (Link Entity)
-- ============================================================================
-- Each record represents a shareable interview link created by an admin.
-- Multiple sessions can be created from a single interviewer link.
CREATE TABLE IF NOT EXISTS onboarding_interviewers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    -- Shareable token used in public URL: /interview/{token}
    token TEXT NOT NULL UNIQUE,

    -- Input URLs
    website_url TEXT NOT NULL,
    knowledge_base_url TEXT,

    -- Processing state
    processing_status TEXT DEFAULT 'pending' CHECK (processing_status IN (
        'pending',
        'processing',
        'completed',
        'failed'
    )),
    processing_error TEXT,

    -- Processed content
    extracted_content JSONB,  -- combined extraction from website + KB URLs
    facets JSONB,             -- structured business facets from extraction

    -- Generated interview rubric (shared across all sessions from this link)
    interview_rubric JSONB,

    -- Display metadata
    name TEXT,         -- auto-derived from website content (e.g., company name)
    description TEXT,  -- brief description

    -- Status
    is_active BOOLEAN DEFAULT TRUE,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes
CREATE UNIQUE INDEX idx_onboarding_interviewers_token ON onboarding_interviewers(token);
CREATE INDEX idx_onboarding_interviewers_org ON onboarding_interviewers(organization_id);
CREATE INDEX idx_onboarding_interviewers_created_by ON onboarding_interviewers(created_by_user_id);

-- Updated_at trigger
CREATE TRIGGER onboarding_interviewers_updated_at
    BEFORE UPDATE ON onboarding_interviewers
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

COMMENT ON TABLE onboarding_interviewers IS 'Shareable interview link entities created by admins';
COMMENT ON COLUMN onboarding_interviewers.token IS 'URL-safe random token for the public interview link';
COMMENT ON COLUMN onboarding_interviewers.facets IS 'Structured business facets extracted from URLs';
COMMENT ON COLUMN onboarding_interviewers.interview_rubric IS 'Interview plan shared by all sessions from this link';


-- ============================================================================
-- 2. ADD COLUMNS TO ONBOARDING INTERVIEWER SESSIONS
-- ============================================================================

-- Link sessions to their parent interviewer (nullable for backward compat with old sessions)
ALTER TABLE onboarding_interviewer_sessions
    ADD COLUMN IF NOT EXISTS interviewer_id UUID REFERENCES onboarding_interviewers(id) ON DELETE CASCADE;

-- Interviewee identification (optional, collected at start of public interview)
ALTER TABLE onboarding_interviewer_sessions
    ADD COLUMN IF NOT EXISTS interviewee_name TEXT;

ALTER TABLE onboarding_interviewer_sessions
    ADD COLUMN IF NOT EXISTS interviewee_email TEXT;

-- Summary generated after interview completion (shown to interviewee)
ALTER TABLE onboarding_interviewer_sessions
    ADD COLUMN IF NOT EXISTS summary TEXT;

-- Index on interviewer_id for efficient session listing
CREATE INDEX IF NOT EXISTS idx_onboarding_sessions_interviewer ON onboarding_interviewer_sessions(interviewer_id);


-- ============================================================================
-- 3. ADD SUGGESTED ANSWERS TO ENTRIES
-- ============================================================================

-- Suggested answer chips that the AI provides alongside questions
ALTER TABLE onboarding_interviewer_entries
    ADD COLUMN IF NOT EXISTS suggested_answers JSONB;

COMMENT ON COLUMN onboarding_interviewer_entries.suggested_answers IS 'List of suggested answer strings shown as clickable chips';


-- ============================================================================
-- 4. RLS POLICIES FOR ONBOARDING INTERVIEWERS
-- ============================================================================

ALTER TABLE onboarding_interviewers ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view interviewers from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewers'
          AND policyname = 'Users can view interviewers from their organization'
    ) THEN
        CREATE POLICY "Users can view interviewers from their organization"
            ON onboarding_interviewers
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create interviewers for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewers'
          AND policyname = 'Users can create interviewers for their organization'
    ) THEN
        CREATE POLICY "Users can create interviewers for their organization"
            ON onboarding_interviewers
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update interviewers from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewers'
          AND policyname = 'Users can update interviewers from their organization'
    ) THEN
        CREATE POLICY "Users can update interviewers from their organization"
            ON onboarding_interviewers
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete interviewers from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewers'
          AND policyname = 'Users can delete interviewers from their organization'
    ) THEN
        CREATE POLICY "Users can delete interviewers from their organization"
            ON onboarding_interviewers
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;


-- ============================================================================
-- 5. PUBLIC ACCESS POLICY FOR SESSIONS (token-based access)
-- ============================================================================
-- Public interview sessions are created via the public API without auth.
-- The backend handles access control via token validation, but we need
-- a permissive policy for the service role used by the backend.
-- The existing RLS policies already allow org-scoped access for admin queries.
-- For public endpoint access, the backend uses a service role that bypasses RLS.
