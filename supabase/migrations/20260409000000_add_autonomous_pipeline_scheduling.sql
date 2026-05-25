-- Migration: Add autonomous pipeline scheduling infrastructure
-- Date: 2026-04-09
-- Description: Extends knowledge_gap_analysis_schedules with auto-run columns
--   and creates a new optimization_pipeline_schedules table for per-org
--   opt-in autonomous pipeline execution.

-- ═══════════════════════════════════════════════════════════════
-- 1. Add auto-run columns to knowledge_gap_analysis_schedules
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_analysis_schedules
    ADD COLUMN IF NOT EXISTS auto_run_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS auto_run_cadence_hours INTEGER NOT NULL DEFAULT 24,
    ADD COLUMN IF NOT EXISTS auto_run_config JSONB;

COMMENT ON COLUMN knowledge_gap_analysis_schedules.auto_run_enabled IS 'Opt-in toggle for autonomous scheduled runs (default off)';
COMMENT ON COLUMN knowledge_gap_analysis_schedules.auto_run_cadence_hours IS 'Minimum hours between autonomous runs (default 24, floor 12)';
COMMENT ON COLUMN knowledge_gap_analysis_schedules.auto_run_config IS 'Smart trace selection overrides: max_traces, min_session_turns, exclude_errored, max_traces_per_day, etc.';

-- ═══════════════════════════════════════════════════════════════
-- 2. Create optimization_pipeline_schedules
-- ═══════════════════════════════════════════════════════════════

CREATE TABLE IF NOT EXISTS optimization_pipeline_schedules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    auto_run_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    auto_run_cadence_hours INTEGER NOT NULL DEFAULT 168,  -- 7 days
    auto_run_config JSONB,
    last_run_at TIMESTAMP WITH TIME ZONE,
    last_run_status VARCHAR(32),
    first_run_at TIMESTAMP WITH TIME ZONE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    CONSTRAINT uq_opt_schedules_org UNIQUE (organization_id)
);

CREATE INDEX IF NOT EXISTS idx_opt_schedules_org ON optimization_pipeline_schedules(organization_id);

-- ═══════════════════════════════════════════════════════════════
-- updated_at trigger for optimization_pipeline_schedules
-- ═══════════════════════════════════════════════════════════════

-- Reuse the existing trigger function from the knowledge gap migration
DROP TRIGGER IF EXISTS opt_schedules_updated_at ON optimization_pipeline_schedules;
CREATE TRIGGER opt_schedules_updated_at
    BEFORE UPDATE ON optimization_pipeline_schedules
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

-- ═══════════════════════════════════════════════════════════════
-- Row-Level Security
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE optimization_pipeline_schedules ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'optimization_pipeline_schedules'
          AND policyname = 'Users can view optimization schedules from their organization'
    ) THEN
        CREATE POLICY "Users can view optimization schedules from their organization"
            ON optimization_pipeline_schedules
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'optimization_pipeline_schedules'
          AND policyname = 'Users can create optimization schedules for their organization'
    ) THEN
        CREATE POLICY "Users can create optimization schedules for their organization"
            ON optimization_pipeline_schedules
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'optimization_pipeline_schedules'
          AND policyname = 'Users can update optimization schedules from their organization'
    ) THEN
        CREATE POLICY "Users can update optimization schedules from their organization"
            ON optimization_pipeline_schedules
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ═══════════════════════════════════════════════════════════════
-- Comments
-- ═══════════════════════════════════════════════════════════════

COMMENT ON TABLE optimization_pipeline_schedules IS 'Per-org autonomous scheduling config for prompt optimization pipeline';
COMMENT ON COLUMN optimization_pipeline_schedules.auto_run_enabled IS 'Opt-in toggle for autonomous scheduled runs (default off)';
COMMENT ON COLUMN optimization_pipeline_schedules.auto_run_cadence_hours IS 'Minimum hours between autonomous runs (default 168 = 7 days, floor 72)';
COMMENT ON COLUMN optimization_pipeline_schedules.auto_run_config IS 'Smart trace selection overrides: max_traces, min_session_turns, exclude_errored, max_traces_per_day, score_threshold, etc.';
