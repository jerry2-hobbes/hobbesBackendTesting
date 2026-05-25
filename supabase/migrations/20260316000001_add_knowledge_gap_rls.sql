-- Migration: Add RLS policies for knowledge gap analysis tables
-- Date: 2026-03-16
-- Description: Enable Row Level Security on all knowledge gap tables
--   with organization-scoped policies

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_analysis_schedules
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_analysis_schedules ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_schedules'
          AND policyname = 'Users can view kg schedules from their organization'
    ) THEN
        CREATE POLICY "Users can view kg schedules from their organization"
            ON knowledge_gap_analysis_schedules
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_schedules'
          AND policyname = 'Users can create kg schedules for their organization'
    ) THEN
        CREATE POLICY "Users can create kg schedules for their organization"
            ON knowledge_gap_analysis_schedules
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_schedules'
          AND policyname = 'Users can update kg schedules from their organization'
    ) THEN
        CREATE POLICY "Users can update kg schedules from their organization"
            ON knowledge_gap_analysis_schedules
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_analysis_runs
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_analysis_runs ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_runs'
          AND policyname = 'Users can view kg runs from their organization'
    ) THEN
        CREATE POLICY "Users can view kg runs from their organization"
            ON knowledge_gap_analysis_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_runs'
          AND policyname = 'Users can create kg runs for their organization'
    ) THEN
        CREATE POLICY "Users can create kg runs for their organization"
            ON knowledge_gap_analysis_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_analysis_runs'
          AND policyname = 'Users can update kg runs from their organization'
    ) THEN
        CREATE POLICY "Users can update kg runs from their organization"
            ON knowledge_gap_analysis_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_raw_findings
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_raw_findings ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_raw_findings'
          AND policyname = 'Users can view kg findings from their organization'
    ) THEN
        CREATE POLICY "Users can view kg findings from their organization"
            ON knowledge_gap_raw_findings
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_raw_findings'
          AND policyname = 'Users can create kg findings for their organization'
    ) THEN
        CREATE POLICY "Users can create kg findings for their organization"
            ON knowledge_gap_raw_findings
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_raw_findings'
          AND policyname = 'Users can update kg findings from their organization'
    ) THEN
        CREATE POLICY "Users can update kg findings from their organization"
            ON knowledge_gap_raw_findings
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_raw_findings'
          AND policyname = 'Users can delete kg findings from their organization'
    ) THEN
        CREATE POLICY "Users can delete kg findings from their organization"
            ON knowledge_gap_raw_findings
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ═══════════════════════════════════════════════════════════════
-- knowledge_gap_summaries
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_summaries ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_summaries'
          AND policyname = 'Users can view kg summaries from their organization'
    ) THEN
        CREATE POLICY "Users can view kg summaries from their organization"
            ON knowledge_gap_summaries
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_summaries'
          AND policyname = 'Users can create kg summaries for their organization'
    ) THEN
        CREATE POLICY "Users can create kg summaries for their organization"
            ON knowledge_gap_summaries
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_summaries'
          AND policyname = 'Users can update kg summaries from their organization'
    ) THEN
        CREATE POLICY "Users can update kg summaries from their organization"
            ON knowledge_gap_summaries
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_summaries'
          AND policyname = 'Users can delete kg summaries from their organization'
    ) THEN
        CREATE POLICY "Users can delete kg summaries from their organization"
            ON knowledge_gap_summaries
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;
