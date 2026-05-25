-- Migration: Add RLS policies for onboarding interviewer tables
-- Date: 2026-02-05
-- Description: Enable Row Level Security on onboarding interviewer tables with organization-scoped policies

-- ============================================================================
-- 1. ONBOARDING INTERVIEWER SESSIONS RLS
-- ============================================================================

-- Enable Row Level Security
ALTER TABLE onboarding_interviewer_sessions ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view sessions from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_sessions'
          AND policyname = 'Users can view sessions from their organization'
    ) THEN
        CREATE POLICY "Users can view sessions from their organization"
            ON onboarding_interviewer_sessions
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create sessions for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_sessions'
          AND policyname = 'Users can create sessions for their organization'
    ) THEN
        CREATE POLICY "Users can create sessions for their organization"
            ON onboarding_interviewer_sessions
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update sessions from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_sessions'
          AND policyname = 'Users can update sessions from their organization'
    ) THEN
        CREATE POLICY "Users can update sessions from their organization"
            ON onboarding_interviewer_sessions
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete sessions from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_sessions'
          AND policyname = 'Users can delete sessions from their organization'
    ) THEN
        CREATE POLICY "Users can delete sessions from their organization"
            ON onboarding_interviewer_sessions
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;


-- ============================================================================
-- 2. ONBOARDING INTERVIEWER ASSETS RLS
-- ============================================================================

-- Enable Row Level Security
ALTER TABLE onboarding_interviewer_assets ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view assets from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_assets'
          AND policyname = 'Users can view assets from their organization sessions'
    ) THEN
        CREATE POLICY "Users can view assets from their organization sessions"
            ON onboarding_interviewer_assets
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_assets.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can create assets for sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_assets'
          AND policyname = 'Users can create assets for their organization sessions'
    ) THEN
        CREATE POLICY "Users can create assets for their organization sessions"
            ON onboarding_interviewer_assets
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_assets.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update assets from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_assets'
          AND policyname = 'Users can update assets from their organization sessions'
    ) THEN
        CREATE POLICY "Users can update assets from their organization sessions"
            ON onboarding_interviewer_assets
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_assets.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_assets.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete assets from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_assets'
          AND policyname = 'Users can delete assets from their organization sessions'
    ) THEN
        CREATE POLICY "Users can delete assets from their organization sessions"
            ON onboarding_interviewer_assets
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_assets.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;


-- ============================================================================
-- 3. ONBOARDING INTERVIEWER ENTRIES RLS
-- ============================================================================

-- Enable Row Level Security
ALTER TABLE onboarding_interviewer_entries ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view entries from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_entries'
          AND policyname = 'Users can view entries from their organization sessions'
    ) THEN
        CREATE POLICY "Users can view entries from their organization sessions"
            ON onboarding_interviewer_entries
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_entries.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can create entries for sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_entries'
          AND policyname = 'Users can create entries for their organization sessions'
    ) THEN
        CREATE POLICY "Users can create entries for their organization sessions"
            ON onboarding_interviewer_entries
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_entries.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update entries from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_entries'
          AND policyname = 'Users can update entries from their organization sessions'
    ) THEN
        CREATE POLICY "Users can update entries from their organization sessions"
            ON onboarding_interviewer_entries
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_entries.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_entries.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete entries from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_interviewer_entries'
          AND policyname = 'Users can delete entries from their organization sessions'
    ) THEN
        CREATE POLICY "Users can delete entries from their organization sessions"
            ON onboarding_interviewer_entries
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_interviewer_entries.session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;


-- ============================================================================
-- 4. ONBOARDING AGENT TEMPLATES RLS
-- ============================================================================

-- Enable Row Level Security
ALTER TABLE onboarding_agent_templates ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view templates from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_agent_templates'
          AND policyname = 'Users can view templates from their organization sessions'
    ) THEN
        CREATE POLICY "Users can view templates from their organization sessions"
            ON onboarding_agent_templates
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_agent_templates.onboarding_session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can create templates for sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_agent_templates'
          AND policyname = 'Users can create templates for their organization sessions'
    ) THEN
        CREATE POLICY "Users can create templates for their organization sessions"
            ON onboarding_agent_templates
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_agent_templates.onboarding_session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update templates from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_agent_templates'
          AND policyname = 'Users can update templates from their organization sessions'
    ) THEN
        CREATE POLICY "Users can update templates from their organization sessions"
            ON onboarding_agent_templates
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_agent_templates.onboarding_session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_agent_templates.onboarding_session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete templates from sessions in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'onboarding_agent_templates'
          AND policyname = 'Users can delete templates from their organization sessions'
    ) THEN
        CREATE POLICY "Users can delete templates from their organization sessions"
            ON onboarding_agent_templates
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM onboarding_interviewer_sessions s
                    WHERE s.id = onboarding_agent_templates.onboarding_session_id
                      AND s.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;
