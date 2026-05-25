-- Create prompt optimization tracking table
-- Tracks optimization runs per organization, processed traces, and proposed changes

CREATE TABLE IF NOT EXISTS prompt_optimization_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    prompt_name TEXT NOT NULL,
    
    -- Run timing
    run_started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    run_completed_at TIMESTAMP WITH TIME ZONE,
    
    -- Run status: pending | running | completed | failed | review
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    
    -- Trace processing
    last_trace_date TIMESTAMP WITH TIME ZONE,
    trace_count INTEGER DEFAULT 0,
    low_score_count INTEGER DEFAULT 0,
    trace_ids_processed JSONB DEFAULT '[]'::jsonb,
    
    -- Analysis results
    evaluators_analyzed JSONB DEFAULT '{}'::jsonb,
    failure_patterns JSONB DEFAULT '[]'::jsonb,
    
    -- Changes proposed by correction agent
    changes_proposed JSONB DEFAULT '[]'::jsonb,
    changes_summary TEXT,
    
    -- Prompt versioning
    original_prompt_version TEXT,
    new_prompt_version TEXT,
    prompt_diff TEXT,
    
    -- Configuration used
    config JSONB DEFAULT '{}'::jsonb,
    
    -- Audit
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_org_id ON prompt_optimization_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_status ON prompt_optimization_runs(status);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_created_at ON prompt_optimization_runs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_prompt_opt_runs_prompt_name ON prompt_optimization_runs(prompt_name);

-- Updated_at trigger
CREATE OR REPLACE FUNCTION update_prompt_optimization_runs_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prompt_optimization_runs_updated_at ON prompt_optimization_runs;
CREATE TRIGGER prompt_optimization_runs_updated_at
    BEFORE UPDATE ON prompt_optimization_runs
    FOR EACH ROW
    EXECUTE FUNCTION update_prompt_optimization_runs_updated_at();

-- Enable RLS
ALTER TABLE prompt_optimization_runs ENABLE ROW LEVEL SECURITY;

-- RLS Policies
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_optimization_runs'
          AND policyname = 'Users can view prompt optimization runs from their organization'
    ) THEN
        CREATE POLICY "Users can view prompt optimization runs from their organization"
            ON prompt_optimization_runs
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_optimization_runs'
          AND policyname = 'Users can create prompt optimization runs for their organization'
    ) THEN
        CREATE POLICY "Users can create prompt optimization runs for their organization"
            ON prompt_optimization_runs
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'prompt_optimization_runs'
          AND policyname = 'Users can update prompt optimization runs from their organization'
    ) THEN
        CREATE POLICY "Users can update prompt optimization runs from their organization"
            ON prompt_optimization_runs
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Add comment
COMMENT ON TABLE prompt_optimization_runs IS 'Tracks prompt optimization pipeline runs per organization';
