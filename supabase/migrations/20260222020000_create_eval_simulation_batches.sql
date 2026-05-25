-- Create eval_simulation_batches table
-- Groups multiple eval_runs (one per dataset) into a single logical batch.
-- Supports multi-dataset evaluation and links to prompt optimization runs.

CREATE TABLE IF NOT EXISTS eval_simulation_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    prompt_name TEXT NOT NULL,

    -- Datasets included in this batch
    dataset_names JSONB DEFAULT '[]'::jsonb,
    -- Example: ["dataset_1", "dataset_2"]

    -- Status: pending | running | scoring | completed | optimizing | optimization_complete | failed
    status TEXT NOT NULL DEFAULT 'pending',

    -- Rolled-up score averages across all runs in this batch
    aggregate_metrics JSONB,
    -- Example: {"score_averages": {"evaluator_name": 85.5}, "total_items": 10, "scored_items": 10}

    -- Link to prompt optimization run (set when optimizer is triggered)
    optimization_run_id UUID REFERENCES prompt_optimization_runs(id) ON DELETE SET NULL,

    -- Additional metadata
    metadata JSONB DEFAULT '{}'::jsonb,

    -- Audit
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_eval_simulation_batches_org_id ON eval_simulation_batches(organization_id);
CREATE INDEX IF NOT EXISTS idx_eval_simulation_batches_status ON eval_simulation_batches(status);
CREATE INDEX IF NOT EXISTS idx_eval_simulation_batches_created_at ON eval_simulation_batches(created_at DESC);

-- Updated_at trigger
CREATE OR REPLACE FUNCTION update_eval_simulation_batches_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS eval_simulation_batches_updated_at ON eval_simulation_batches;
CREATE TRIGGER eval_simulation_batches_updated_at
    BEFORE UPDATE ON eval_simulation_batches
    FOR EACH ROW
    EXECUTE FUNCTION update_eval_simulation_batches_updated_at();

-- Enable RLS
ALTER TABLE eval_simulation_batches ENABLE ROW LEVEL SECURITY;

-- RLS Policies
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_simulation_batches'
          AND policyname = 'Users can view batches from their organization'
    ) THEN
        CREATE POLICY "Users can view batches from their organization"
            ON eval_simulation_batches
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_simulation_batches'
          AND policyname = 'Users can create batches for their organization'
    ) THEN
        CREATE POLICY "Users can create batches for their organization"
            ON eval_simulation_batches
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'eval_simulation_batches'
          AND policyname = 'Users can update batches from their organization'
    ) THEN
        CREATE POLICY "Users can update batches from their organization"
            ON eval_simulation_batches
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE eval_simulation_batches IS 'Groups multiple eval_runs across datasets into a single logical batch for multi-dataset evaluation and prompt optimization';

-- Link eval runs to simulation batches
ALTER TABLE eval_runs
ADD COLUMN IF NOT EXISTS batch_id UUID REFERENCES eval_simulation_batches(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_eval_runs_batch_id ON eval_runs(batch_id);

COMMENT ON COLUMN eval_runs.batch_id IS 'Optional FK to eval_simulation_batches for grouping runs across datasets';
