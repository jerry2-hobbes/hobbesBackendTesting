-- Create prompt A/B test runs table
-- Tracks A/B test comparisons between production and optimized prompts
-- Each row links to a prompt_optimization_runs row that triggered it

CREATE TABLE IF NOT EXISTS prompt_ab_test_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    optimization_run_id UUID NOT NULL REFERENCES prompt_optimization_runs(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    prompt_name TEXT NOT NULL,

    -- Prompt versions being compared
    production_prompt_version TEXT,
    staging_prompt_version TEXT,

    -- Datasets used for evaluation
    datasets_used JSONB DEFAULT '[]'::jsonb,
    -- Example: [{"dataset_name": "...", "item_count": 3}]

    -- Experiment run references (per dataset)
    production_run_ids JSONB DEFAULT '[]'::jsonb,
    staging_run_ids JSONB DEFAULT '[]'::jsonb,
    -- Example: [{"dataset_name": "...", "langfuse_run_name": "...", "eval_run_id": null, "trace_ids": ["..."]}]

    -- Aggregated scores per evaluator
    production_scores JSONB DEFAULT '{}'::jsonb,
    staging_scores JSONB DEFAULT '{}'::jsonb,
    -- Example: {"evaluator_name": {"avg_score": 0.85, "trace_count": 6}}

    -- Overall averages
    production_overall_avg DOUBLE PRECISION,
    staging_overall_avg DOUBLE PRECISION,

    -- Result: passed | failed | inconclusive
    result TEXT,

    -- Status: running | scoring | comparing | completed | failed
    status TEXT NOT NULL DEFAULT 'running',
    error_message TEXT,

    -- Timing
    started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    completed_at TIMESTAMP WITH TIME ZONE,

    -- Audit
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_prompt_ab_test_runs_org_id ON prompt_ab_test_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_prompt_ab_test_runs_opt_run ON prompt_ab_test_runs(optimization_run_id);
CREATE INDEX IF NOT EXISTS idx_prompt_ab_test_runs_status ON prompt_ab_test_runs(status);
CREATE INDEX IF NOT EXISTS idx_prompt_ab_test_runs_created_at ON prompt_ab_test_runs(created_at DESC);

-- Updated_at trigger
CREATE OR REPLACE FUNCTION update_prompt_ab_test_runs_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prompt_ab_test_runs_updated_at ON prompt_ab_test_runs;
CREATE TRIGGER prompt_ab_test_runs_updated_at
    BEFORE UPDATE ON prompt_ab_test_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_prompt_ab_test_runs_updated_at();

-- Enable RLS
ALTER TABLE prompt_ab_test_runs ENABLE ROW LEVEL SECURITY;

-- RLS Policies
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_ab_test_runs'
          AND policyname = 'Users can view AB test runs from their organization'
    ) THEN
        CREATE POLICY "Users can view AB test runs from their organization"
            ON prompt_ab_test_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_ab_test_runs'
          AND policyname = 'Users can create AB test runs for their organization'
    ) THEN
        CREATE POLICY "Users can create AB test runs for their organization"
            ON prompt_ab_test_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_ab_test_runs'
          AND policyname = 'Users can update AB test runs from their organization'
    ) THEN
        CREATE POLICY "Users can update AB test runs from their organization"
            ON prompt_ab_test_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Add comment
COMMENT ON TABLE prompt_ab_test_runs IS 'Tracks A/B test comparisons between production and optimized prompt versions';
