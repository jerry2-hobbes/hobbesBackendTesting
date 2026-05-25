-- Migration: Create Daytona sandbox runs
-- Created: 2026-05-18 18:04:00 PDT
-- Description: Tracks agent, verification, and customer-facing Daytona
--              sandbox runs for repo-demo orchestration.

BEGIN;

-- ============================================================================
-- TABLE: daytona_sandbox_runs
-- ============================================================================
CREATE TABLE IF NOT EXISTS daytona_sandbox_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    recipe_id UUID REFERENCES daytona_demo_recipes(id) ON DELETE SET NULL,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    run_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    candidate_id TEXT,
    repo_index_id TEXT,
    repo_url TEXT,
    sandbox_id TEXT,
    daytona_region TEXT,
    preview_url TEXT,

    preview_urls_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    launch_plan_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    checks_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    failure_bundle_json JSONB,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,

    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT daytona_sandbox_runs_run_type_check
        CHECK (run_type IN ('agent', 'verification', 'demo')),
    CONSTRAINT daytona_sandbox_runs_status_check
        CHECK (status IN ('queued', 'creating', 'running', 'passed', 'failed', 'stopped', 'expired', 'deleted'))
);

CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_org_created
    ON daytona_sandbox_runs(organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_recipe_created
    ON daytona_sandbox_runs(recipe_id, created_at DESC)
    WHERE recipe_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_org_status
    ON daytona_sandbox_runs(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_sandbox_id
    ON daytona_sandbox_runs(sandbox_id)
    WHERE sandbox_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_candidate
    ON daytona_sandbox_runs(candidate_id)
    WHERE candidate_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_daytona_sandbox_runs_expires
    ON daytona_sandbox_runs(expires_at)
    WHERE expires_at IS NOT NULL;

-- ============================================================================
-- TRIGGER: Auto-update updated_at timestamp
-- ============================================================================
CREATE OR REPLACE FUNCTION update_daytona_sandbox_runs_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_daytona_sandbox_runs_updated_at
    ON daytona_sandbox_runs;

CREATE TRIGGER trigger_daytona_sandbox_runs_updated_at
    BEFORE UPDATE ON daytona_sandbox_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_daytona_sandbox_runs_updated_at();

-- ============================================================================
-- RLS
-- ============================================================================
ALTER TABLE daytona_sandbox_runs ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_sandbox_runs'
          AND policyname = 'Users can view Daytona sandbox runs from their organization'
    ) THEN
        CREATE POLICY "Users can view Daytona sandbox runs from their organization"
            ON daytona_sandbox_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_sandbox_runs'
          AND policyname = 'Users can create Daytona sandbox runs for their organization'
    ) THEN
        CREATE POLICY "Users can create Daytona sandbox runs for their organization"
            ON daytona_sandbox_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_sandbox_runs'
          AND policyname = 'Users can update Daytona sandbox runs from their organization'
    ) THEN
        CREATE POLICY "Users can update Daytona sandbox runs from their organization"
            ON daytona_sandbox_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'daytona_sandbox_runs'
          AND policyname = 'Users can delete Daytona sandbox runs from their organization'
    ) THEN
        CREATE POLICY "Users can delete Daytona sandbox runs from their organization"
            ON daytona_sandbox_runs
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- COMMENTS
-- ============================================================================
COMMENT ON TABLE daytona_sandbox_runs IS 'Lifecycle records for agent, verification, and customer-facing Daytona sandbox runs.';
COMMENT ON COLUMN daytona_sandbox_runs.run_type IS 'Sandbox purpose: agent exploration, candidate verification, or customer-facing demo launch.';
COMMENT ON COLUMN daytona_sandbox_runs.status IS 'Lifecycle state for the Daytona sandbox run.';
COMMENT ON COLUMN daytona_sandbox_runs.candidate_id IS 'Recipe candidate id this run verified, when applicable.';
COMMENT ON COLUMN daytona_sandbox_runs.repo_index_id IS 'Code indexing repo index id used to produce the candidate or context.';
COMMENT ON COLUMN daytona_sandbox_runs.preview_urls_json IS 'Preview URLs created for services in the sandbox.';
COMMENT ON COLUMN daytona_sandbox_runs.launch_plan_json IS 'Sanitized launch plan used for the sandbox; excludes secret values.';
COMMENT ON COLUMN daytona_sandbox_runs.checks_json IS 'Structured verification checks recorded for the run.';
COMMENT ON COLUMN daytona_sandbox_runs.failure_bundle_json IS 'Failure reason and repair context for failed sandbox runs.';
COMMENT ON COLUMN daytona_sandbox_runs.metadata_json IS 'Non-sensitive orchestration metadata for future async workers and repair loops.';

COMMIT;
